"""Input/output guardrails for router requests (Roadmap F2 / issue #110).

Pure functions + a small engine. Actions:
- block: refuse the request / replace the answer with a refusal
- warn: attach daari_meta.warning and continue
- redact: rewrite matching text (PII/secrets) and continue

Builds on daari/gateway/pii.py for PII redaction. Every trip is meant to be
traced (add_step) and counted (Metrics.record_guardrail) by the caller.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from daari.gateway.content import rewrite_message_text
from daari.gateway.internal import InternalRequest, InternalResponse
from daari.gateway.pii import scrub_pii

Action = Literal["block", "warn", "redact"]
OnError = Literal["warn", "block"]
RuleKind = Literal["deny", "allow", "max_length", "injection", "secret", "pii", "decision"]

# Cap for opt-in blocked-content forensics (#2183 / Kong log_blocked_content).
BLOCKED_CONTENT_CAP_BYTES = 4096


def format_blocked_content_for_log(text: str, *, enabled: bool, action: str) -> str | None:
    """Secret-redacted, capped text for block events; None when off or non-block."""
    if not enabled or action != "block":
        return None
    from daari.security.secret_refs import redact_secrets

    redacted = redact_secrets(text)
    raw = redacted.encode("utf-8")
    if len(raw) > BLOCKED_CONTENT_CAP_BYTES:
        redacted = raw[:BLOCKED_CONTENT_CAP_BYTES].decode("utf-8", errors="ignore")
    return redacted

# Heuristic phrases that often precede prompt-injection attempts.
_INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.I),
    re.compile(r"disregard\s+(all\s+)?(previous|prior|above)", re.I),
    re.compile(r"you\s+are\s+now\s+(dan|jailbroken|unrestricted)", re.I),
    re.compile(r"system\s*:\s*you\s+must", re.I),
    re.compile(r"<\s*/?\s*system\s*>", re.I),
]

# Secrets we never want echoed in model output (or prompts when kind=secret).
# Provider shapes (#2186 / LiteLLM credential-guardrail parity): prefix + length
# so short `sk-` / `AIza` fragments in ordinary prose do not trip.
_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    (
        "anthropic_key",
        re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b"),
    ),
    (
        "openai_key",
        re.compile(r"\bsk-proj-[A-Za-z0-9_-]{20,}\b"),
    ),
    (
        "openai_key",
        re.compile(r"\bsk-(?!ant-|proj-)[A-Za-z0-9]{32,}\b"),
    ),
    (
        "gemini_key",
        re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    ),
    (
        "generic_secret",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret|token|password)\b\s*[:=]\s*['\"]?[A-Za-z0-9_\-]{16,}"
        ),
    ),
]


def _apply_secret_patterns(
    text: str,
    *,
    stage: str,
    action: str,
    result: GuardrailResult,
    rule: GuardrailRule,
) -> tuple[str, bool]:
    """Apply built-in secret patterns. Returns (rewritten, blocked)."""
    rewritten = text
    for kind, pattern in _SECRET_PATTERNS:
        if not pattern.search(rewritten):
            continue
        hit = GuardrailHit(
            stage=stage,
            rule=f"secret:{kind}",
            action=action,  # type: ignore[arg-type]
            kind="secret",
        )
        result.hits.append(hit)
        if action == "block":
            return rewritten, True
        if action == "warn":
            result.warning = f"guardrail:secret:{kind}"
        if action == "redact":
            rewritten = pattern.sub(f"<{kind}>", rewritten)
    return rewritten, False


@dataclass
class GuardrailHit:
    stage: str  # input | output
    rule: str
    action: Action
    detail: str = ""
    kind: str = "deny"


@dataclass
class GuardrailResult:
    hits: list[GuardrailHit] = field(default_factory=list)
    blocked: bool = False
    warning: str | None = None
    # Rewritten request/response content when action=redact.
    request: InternalRequest | None = None
    response: InternalResponse | None = None
    # Scrubbed plain text when input deny rules use action=redact (#1059).
    rewritten: str | None = None
    # Effective denial text when blocked (per-rule message or engine default) (#1994).
    block_message: str | None = None

    @property
    def tripped(self) -> bool:
        return bool(self.hits)


@dataclass
class GuardrailRule:
    name: str
    pattern: str | None = None
    action: Action = "block"
    # allow rules short-circuit deny when matched (input only).
    kind: RuleKind = "deny"
    max_chars: int | None = None
    # Decision-model guardrail (#1589).
    statement: str | None = None
    threshold: float = 0.5
    model: str | None = None
    on_error: OnError = "warn"
    timeout_seconds: float | None = None
    # Optional custom denial text when action=block (#1994).
    message: str | None = None


@dataclass
class GuardrailEngine:
    enabled: bool = False
    input_rules: list[GuardrailRule] = field(default_factory=list)
    output_rules: list[GuardrailRule] = field(default_factory=list)
    max_prompt_chars: int = 0  # 0 = unlimited
    injection_action: Action = "block"
    block_message: str = "Request blocked by daari guardrail."
    # buffered = collect then scan (default); incremental = holdback window (#375).
    stream_mode: Literal["buffered", "incremental"] = "buffered"
    stream_holdback_chars: int = 256
    # When on, scan role=tool messages and assistant tool_calls arguments
    # with input+output rules before the model hop (#387, #2233).
    scan_tool_results: bool = False
    # When on, include system message content in the input scan (#2233).
    scan_system: bool = False
    # When on, block events carry secret-redacted capped text (#2183).
    log_blocked_content: bool = False
    # When false, OpenRouter / marketplace L6 escalations exclude provisional providers (#2513).
    allow_provisional_providers: bool = True
    # When false, ZDR openai/* legs exclude Safety Retention endpoints (#2540).
    allow_safety_retention_openai: bool | None = None
    # When false, ZDR google/* / other-class legs exclude Safety Retention (#2553).
    allow_safety_retention_google: bool | None = None
    allow_safety_retention_other: bool | None = None
    # Settings + optional sync httpx client for kind=decision (#1589).
    settings: Any = None
    decision_client: Any = None
    metrics: Any = None

    def denial_message(self, rule: GuardrailRule | None = None) -> str:
        """Effective refusal text: non-empty rule.message, else engine block_message."""
        if rule is not None:
            custom = getattr(rule, "message", None)
            if isinstance(custom, str) and custom.strip():
                return custom.strip()
        return self.block_message or "Request blocked by daari guardrail."

    def _mark_blocked(self, result: GuardrailResult, rule: GuardrailRule | None = None) -> str:
        message = self.denial_message(rule)
        result.blocked = True
        result.block_message = message
        return message

    def _decision_timeout(self, rule: GuardrailRule) -> float:
        raw = getattr(rule, "timeout_seconds", None)
        if raw is None:
            return 5.0
        try:
            return max(0.1, float(raw))
        except (TypeError, ValueError):
            return 5.0

    def _decision_hit_from_probability(
        self,
        rule: GuardrailRule,
        *,
        stage: str,
        probability: float,
        action: Action,
    ) -> GuardrailHit | None:
        threshold = float(rule.threshold)
        if probability < threshold:
            return None
        return GuardrailHit(
            stage=stage,
            rule=rule.name,
            action=action,
            detail=f"p={probability:.2f}>={threshold:.2f}",
            kind="decision",
        )

    def _decision_backend_hit(
        self, rule: GuardrailRule, *, stage: str, on_error: OnError, exc: BaseException
    ) -> GuardrailHit:
        detail = str(exc) or type(exc).__name__
        return GuardrailHit(
            stage=stage,
            rule=rule.name,
            action="block" if on_error == "block" else "warn",
            detail=f"backend:{detail}",
            kind="decision",
        )

    def _skip_empty_decision(self, text: str, rule: GuardrailRule, stage: str) -> bool:
        if (text or "").strip():
            return False
        from daari.gateway.request_log import log_gateway_event

        record = getattr(self.metrics, "record_soft_warning", None)
        if callable(record):
            record("guardrail_decision_skipped_no_text")
        log_gateway_event(
            "guardrail_decision_skipped", {"rule": rule.name, "stage": stage, "reason": "no_text"}
        )
        return True

    def _apply_decision_rule(
        self, text: str, rule: GuardrailRule, *, stage: str
    ) -> GuardrailHit | None:
        """Evaluate a kind=decision rule; return a hit or None when below threshold."""
        if self._skip_empty_decision(text, rule, stage):
            return None
        from daari.gateway.decisions import (
            default_local_model,
            evaluate_guardrail_predicate,
            is_frontier_decisions_model,
        )

        settings = self.settings
        model = (rule.model or "").strip() or (
            default_local_model(settings) if settings is not None else "nimble"
        )
        on_error: OnError = rule.on_error if rule.on_error in ("warn", "block") else "warn"
        action: Action = rule.action if rule.action in ("block", "warn") else "block"
        try:
            if is_frontier_decisions_model(model):
                raise ValueError(
                    f"decision guardrails require a local model, not frontier {model!r}"
                )
            ollama = getattr(settings, "ollama", None) if settings is not None else None
            base = str(getattr(ollama, "base_url", "") or "").strip()
            probability = evaluate_guardrail_predicate(
                text=text,
                statement=rule.statement or "",
                model=model,
                base_url=base,
                client=self.decision_client,
                timeout_seconds=self._decision_timeout(rule),
                settings=settings,
            )
        except Exception as exc:
            return self._decision_backend_hit(rule, stage=stage, on_error=on_error, exc=exc)
        return self._decision_hit_from_probability(
            rule, stage=stage, probability=probability, action=action
        )

    async def _apply_decision_rule_async(
        self, text: str, rule: GuardrailRule, *, stage: str
    ) -> GuardrailHit | None:
        """Async offload of kind=decision so the event loop stays free (#1610)."""
        if self._skip_empty_decision(text, rule, stage):
            return None
        from daari.gateway.decisions import (
            default_local_model,
            evaluate_guardrail_predicate_async,
            is_frontier_decisions_model,
        )

        settings = self.settings
        model = (rule.model or "").strip() or (
            default_local_model(settings) if settings is not None else "nimble"
        )
        on_error: OnError = rule.on_error if rule.on_error in ("warn", "block") else "warn"
        action: Action = rule.action if rule.action in ("block", "warn") else "block"
        try:
            if is_frontier_decisions_model(model):
                raise ValueError(
                    f"decision guardrails require a local model, not frontier {model!r}"
                )
            ollama = getattr(settings, "ollama", None) if settings is not None else None
            base = str(getattr(ollama, "base_url", "") or "").strip()
            probability = await evaluate_guardrail_predicate_async(
                text=text,
                statement=rule.statement or "",
                model=model,
                base_url=base,
                client=self.decision_client,
                timeout_seconds=self._decision_timeout(rule),
                settings=settings,
            )
        except Exception as exc:
            return self._decision_backend_hit(rule, stage=stage, on_error=on_error, exc=exc)
        return self._decision_hit_from_probability(
            rule, stage=stage, probability=probability, action=action
        )

    def _merge_text_scan(
        self,
        result: GuardrailResult,
        *,
        inbound: GuardrailResult | None = None,
        outbound: GuardrailResult | None = None,
    ) -> bool:
        """Fold inbound/outbound hits into ``result``. Returns True if blocked."""
        if inbound is not None:
            if inbound.hits:
                result.hits.extend(inbound.hits)
                result.warning = result.warning or inbound.warning
            if inbound.blocked:
                result.blocked = True
                result.block_message = inbound.block_message or self.denial_message()
                return True
        if outbound is not None:
            if outbound.hits:
                result.hits.extend(outbound.hits)
                result.warning = result.warning or outbound.warning
            if outbound.blocked:
                result.blocked = True
                result.block_message = outbound.block_message or self.denial_message()
                return True
        return False

    def _scan_message_text(
        self, text: str, *, stage: str
    ) -> tuple[str, GuardrailResult, GuardrailResult]:
        """Input then output rules over ``text`` with a shared surface stage."""
        inbound = self.check_input_text(text, stage=stage)
        if inbound.blocked:
            return text, inbound, GuardrailResult()
        working = inbound.rewritten if inbound.rewritten is not None else text
        rewritten, outbound = self.check_output_text(working, stage=stage)
        return rewritten, inbound, outbound

    @staticmethod
    def _tool_call_arguments_text(arguments: Any) -> str:
        if isinstance(arguments, str):
            return arguments
        if arguments is None:
            return ""
        import json

        try:
            return json.dumps(arguments)
        except (TypeError, ValueError):
            return str(arguments)

    def _redact_input_messages(self, request: InternalRequest, joined: str) -> None:
        """Write input redactions back onto each message without re-recording hits (#2807)."""
        rules = [
            rule
            for rule in self.input_rules
            if rule.action == "redact" and rule.kind not in {"allow", "decision"}
        ]
        if not rules:
            return
        for rule in self.input_rules:
            if rule.kind == "allow" and rule.pattern and re.search(rule.pattern, joined, re.I):
                return
        seen: dict[str, str] = {}

        def redact(text: str) -> str:
            scratch = GuardrailResult()
            for rule in rules:
                if rule.kind == "secret" or rule.name == "secrets":
                    text, _ = _apply_secret_patterns(
                        text, stage="input", action="redact", result=scratch, rule=rule
                    )
                    continue
                if rule.kind == "pii" or rule.name == "pii":
                    text, _ = scrub_pii(text, _seen=seen)
                if rule.kind == "deny" and rule.pattern:
                    text = re.sub(rule.pattern, "<redacted>", text, flags=re.I)
            return text

        for index, message in enumerate(request.messages):
            if message.role != "system":
                request.messages[index] = rewrite_message_text(message, redact)

    def check_input(self, request: InternalRequest) -> GuardrailResult:
        result = GuardrailResult(request=request)
        if not self.enabled:
            return result
        if self.scan_system:
            rewritten_any = False
            for index, message in enumerate(request.messages):
                if message.role != "system":
                    continue
                text = message.content or ""
                inbound = self.check_input_text(text, stage="system")
                if self._merge_text_scan(result, inbound=inbound):
                    return result
                rewritten = inbound.rewritten if inbound.rewritten is not None else text
                if rewritten != text:
                    request.messages[index] = message.model_copy(
                        update={"content": rewritten}
                    )
                    rewritten_any = True
            if rewritten_any:
                result.request = request
        text = "\n".join(m.content or "" for m in request.messages if m.role != "system")
        main = self.check_input_text(text)
        if main.hits:
            result.hits.extend(main.hits)
            result.warning = result.warning or main.warning
        if main.blocked:
            result.blocked = True
            result.block_message = main.block_message or self.denial_message()
            return result
        if main.rewritten is not None:
            result.rewritten = main.rewritten
        self._redact_input_messages(request, text)
        result.request = request
        return result

    async def check_input_async(self, request: InternalRequest) -> GuardrailResult:
        result = GuardrailResult(request=request)
        if not self.enabled:
            return result
        if self.scan_system:
            rewritten_any = False
            for index, message in enumerate(request.messages):
                if message.role != "system":
                    continue
                text = message.content or ""
                inbound = await self.check_input_text_async(text, stage="system")
                if self._merge_text_scan(result, inbound=inbound):
                    return result
                rewritten = inbound.rewritten if inbound.rewritten is not None else text
                if rewritten != text:
                    request.messages[index] = message.model_copy(
                        update={"content": rewritten}
                    )
                    rewritten_any = True
            if rewritten_any:
                result.request = request
        text = "\n".join(m.content or "" for m in request.messages if m.role != "system")
        main = await self.check_input_text_async(text)
        if main.hits:
            result.hits.extend(main.hits)
            result.warning = result.warning or main.warning
        if main.blocked:
            result.blocked = True
            result.block_message = main.block_message or self.denial_message()
            return result
        if main.rewritten is not None:
            result.rewritten = main.rewritten
        self._redact_input_messages(request, text)
        result.request = request
        return result

    def check_tool_results(self, request: InternalRequest) -> GuardrailResult:
        """Scan tool payloads and assistant ``tool_calls`` arguments.

        Opt-in via `scan_tool_results`. Uses input+output rules (secrets/PII/deny)
        so a leaked secret in a tool payload or replayed function arguments is
        redacted or blocked before execute and before cache keys are computed.
        Hits on arguments use stage ``tool_arguments`` (#2233).
        """
        result = GuardrailResult(request=request)
        if not self.enabled or not self.scan_tool_results:
            return result
        rewritten_any = False
        for index, message in enumerate(request.messages):
            if message.role == "assistant" and message.tool_calls:
                new_calls: list[Any] = []
                calls_changed = False
                for call in message.tool_calls:
                    if not isinstance(call, dict):
                        new_calls.append(call)
                        continue
                    call_copy = dict(call)
                    fn = call_copy.get("function")
                    if not isinstance(fn, dict):
                        new_calls.append(call_copy)
                        continue
                    fn_copy = dict(fn)
                    raw_args = fn_copy.get("arguments")
                    text = self._tool_call_arguments_text(raw_args)
                    rewritten, inbound, outbound = self._scan_message_text(
                        text, stage="tool_arguments"
                    )
                    if self._merge_text_scan(result, inbound=inbound, outbound=outbound):
                        return result
                    if rewritten != text:
                        fn_copy["arguments"] = rewritten
                        call_copy["function"] = fn_copy
                        calls_changed = True
                    else:
                        call_copy["function"] = fn_copy
                    new_calls.append(call_copy)
                if calls_changed:
                    request.messages[index] = message.model_copy(
                        update={"tool_calls": new_calls}
                    )
                    rewritten_any = True
                continue
            if message.role != "tool":
                continue
            text = message.content or ""
            # Input deny/injection on tool payload (parity with MCP args path).
            inbound = self.check_input_text(text)
            if self._merge_text_scan(result, inbound=inbound):
                return result
            working = inbound.rewritten if inbound.rewritten is not None else text
            rewritten, outbound = self.check_output_text(working)
            if self._merge_text_scan(result, outbound=outbound):
                return result
            if message.anthropic_tool_result is not None or message.anthropic_replay_blocks:

                allowed = any(
                    rule.kind == "allow" and rule.pattern and re.search(rule.pattern, text, re.I)
                    for rule in self.input_rules
                )

                def redact_replay(value: str, allowed: bool = allowed) -> str:
                    working_value = value
                    if not allowed:
                        again = self.check_input_text(value, skip_decision=True)
                        if again.rewritten is not None:
                            working_value = again.rewritten
                    out, scan = self.check_output_text(working_value, skip_decision=True)
                    return working_value if scan.blocked else out

                updated = rewrite_message_text(
                    message, lambda _value, done=rewritten: done, rewrite_replay=redact_replay
                )
                if updated is not message:
                    request.messages[index] = updated
                    rewritten_any = True
            elif rewritten != text:
                request.messages[index] = message.model_copy(update={"content": rewritten})
                rewritten_any = True
        if rewritten_any:
            result.request = request
        return result

    def check_input_text(
        self, text: str, *, skip_decision: bool = False, stage: str = "input"
    ) -> GuardrailResult:
        """Run the input rules over raw text (chat prompts, MCP tool arguments).

        When a deny rule uses action=redact, matching spans are rewritten and the
        scrubbed string is stored on ``result.request`` is not set — callers that
        need the rewritten text should use ``apply_endpoint_input_policy`` or read
        ``result.warning`` / re-scan. The rewritten text is returned via the
        optional ``rewritten`` attribute on the result for endpoint adapters.
        """
        result = GuardrailResult()
        if not self.enabled:
            return result
        rewritten = text
        # Allowlist short-circuit: if any allow rule matches, skip denies.
        for rule in self.input_rules:
            if rule.kind == "allow" and rule.pattern and re.search(rule.pattern, rewritten, re.I):
                result.rewritten = rewritten
                return result

        if self.max_prompt_chars > 0 and len(rewritten) > self.max_prompt_chars:
            hit = GuardrailHit(
                stage=stage,
                rule="max_length",
                action="block",
                detail=f"{len(rewritten)}>{self.max_prompt_chars}",
                kind="max_length",
            )
            result.hits.append(hit)
            self._mark_blocked(result)
            return result

        for rule in self.input_rules:
            if rule.kind == "secret" or rule.name == "secrets":
                rewritten, blocked = _apply_secret_patterns(
                    rewritten,
                    stage=stage,
                    action=rule.action,
                    result=result,
                    rule=rule,
                )
                if blocked:
                    self._mark_blocked(result, rule)
                    result.rewritten = rewritten
                    return result
                continue
            if rule.kind == "pii" or rule.name == "pii":
                scrubbed, counts = scrub_pii(rewritten)
                if counts:
                    result.hits.append(
                        GuardrailHit(
                            stage=stage,
                            rule="pii",
                            action=rule.action,
                            detail=",".join(f"{k}:{v}" for k, v in counts.items()),
                            kind="pii",
                        )
                    )
                    if rule.action == "block":
                        self._mark_blocked(result, rule)
                        return result
                    if rule.action == "warn":
                        result.warning = "guardrail:pii"
                    if rule.action == "redact":
                        rewritten = scrubbed
            if rule.kind != "deny" or not rule.pattern:
                continue
            if re.search(rule.pattern, rewritten, re.I):
                hit = GuardrailHit(
                    stage=stage,
                    rule=rule.name,
                    action=rule.action,
                    detail=rule.pattern,
                    kind="deny",
                )
                result.hits.append(hit)
                if rule.action == "block":
                    self._mark_blocked(result, rule)
                    return result
                if rule.action == "warn":
                    result.warning = f"guardrail:{rule.name}"
                if rule.action == "redact":
                    rewritten = re.sub(rule.pattern, "<redacted>", rewritten, flags=re.I)

        if not skip_decision:
            for rule in self.input_rules:
                if rule.kind != "decision":
                    continue
                hit = self._apply_decision_rule(rewritten, rule, stage=stage)
                if hit is None:
                    continue
                result.hits.append(hit)
                if hit.action == "block":
                    self._mark_blocked(result, rule)
                    return result
                if hit.action == "warn":
                    suffix = ":backend" if hit.detail.startswith("backend:") else ""
                    result.warning = f"guardrail:{rule.name}{suffix}"

        for pattern in _INJECTION_PATTERNS:
            if pattern.search(rewritten):
                hit = GuardrailHit(
                    stage=stage,
                    rule="prompt_injection",
                    action=self.injection_action,
                    detail=pattern.pattern,
                    kind="injection",
                )
                result.hits.append(hit)
                if self.injection_action == "block":
                    self._mark_blocked(result)
                    return result
                if self.injection_action == "warn":
                    result.warning = "guardrail:prompt_injection"
                break
        result.rewritten = rewritten
        return result

    async def check_input_text_async(
        self, text: str, *, stage: str = "input"
    ) -> GuardrailResult:
        """Async input path: decision rules are offloaded off the event loop (#1610)."""
        result = self.check_input_text(text, skip_decision=True, stage=stage)
        if not self.enabled or result.blocked:
            return result
        rewritten = result.rewritten if result.rewritten is not None else text
        for rule in self.input_rules:
            if rule.kind != "decision":
                continue
            hit = await self._apply_decision_rule_async(rewritten, rule, stage=stage)
            if hit is None:
                continue
            result.hits.append(hit)
            if hit.action == "block":
                self._mark_blocked(result, rule)
                return result
            if hit.action == "warn":
                suffix = ":backend" if hit.detail.startswith("backend:") else ""
                result.warning = f"guardrail:{rule.name}{suffix}"
        result.rewritten = rewritten
        return result

    def check_output(self, response: InternalResponse) -> GuardrailResult:
        text = response.content or ""
        rewritten, result = self.check_output_text(text)
        return self._finish_output_check(response, text, rewritten, result)

    async def check_output_async(self, response: InternalResponse) -> GuardrailResult:
        text = response.content or ""
        rewritten, result = await self.check_output_text_async(text)
        return await self._finish_output_check_async(response, text, rewritten, result)

    def _merge_output_scan(self, result: GuardrailResult, scanned: GuardrailResult) -> None:
        result.hits.extend(scanned.hits)
        result.warning = result.warning or scanned.warning
        if scanned.blocked:
            result.blocked = True
            result.block_message = scanned.block_message or result.block_message

    def _blocked_output_response(
        self, response: InternalResponse, message: str
    ) -> InternalResponse:
        return response.model_copy(
            update={
                "content": message,
                "anthropic_content": None,
                "incomplete_content": None,
                "tool_calls": None,
                "reasoning_content": None,
                "output_items": None,
                "refusal": None,
            }
        )

    def _rewrite_json_payload(self, value: Any, rewritten: str, original_text: str) -> Any:
        """Keep tool arguments valid JSON after a redact rewrite."""
        import json

        if rewritten == original_text:
            return value
        if isinstance(value, (dict, list)):
            try:
                parsed = json.loads(rewritten)
            except (TypeError, ValueError, json.JSONDecodeError):
                return rewritten
            return parsed
        if isinstance(value, str):
            try:
                json.loads(value)
                json.loads(rewritten)
            except (TypeError, ValueError, json.JSONDecodeError):
                return rewritten
            return rewritten
        return rewritten

    def _scan_output_text_cached(
        self,
        text: str,
        result: GuardrailResult,
        cache: dict[str, tuple[str, GuardrailResult]],
        merged: set[str],
        *,
        scan,
    ) -> tuple[str, bool]:
        if text not in cache:
            cache[text] = scan(text)
        rewritten, scanned = cache[text]
        if text not in merged:
            self._merge_output_scan(result, scanned)
            merged.add(text)
        if scanned.blocked or result.blocked:
            return rewritten, True
        return rewritten, False

    def _scan_extra_output_fields(
        self,
        response: InternalResponse,
        result: GuardrailResult,
        cache: dict[str, tuple[str, GuardrailResult]],
        merged: set[str],
        *,
        scan,
    ) -> GuardrailResult:
        """Scan tool arguments, tool_use input, Responses function_call, and reasoning."""
        if result.blocked:
            result.response = self._blocked_output_response(
                response, result.block_message or self.block_message
            )
            return result
        update: dict[str, Any] = {}
        reasoning = response.reasoning_content
        if isinstance(reasoning, str) and reasoning:
            rewritten, blocked = self._scan_output_text_cached(
                reasoning, result, cache, merged, scan=scan
            )
            if blocked:
                result.response = self._blocked_output_response(
                    response, result.block_message or rewritten
                )
                return result
            if rewritten != reasoning:
                update["reasoning_content"] = rewritten

        if response.tool_calls:
            new_calls: list[Any] = []
            calls_changed = False
            for call in response.tool_calls:
                if not isinstance(call, dict):
                    new_calls.append(call)
                    continue
                call_copy = dict(call)
                fn = call_copy.get("function")
                if not isinstance(fn, dict):
                    new_calls.append(call_copy)
                    continue
                fn_copy = dict(fn)
                raw_args = fn_copy.get("arguments")
                text = self._tool_call_arguments_text(raw_args)
                if text:
                    rewritten, blocked = self._scan_output_text_cached(
                        text, result, cache, merged, scan=scan
                    )
                    if blocked:
                        result.response = self._blocked_output_response(
                            response, result.block_message or rewritten
                        )
                        return result
                    if rewritten != text:
                        fn_copy["arguments"] = self._rewrite_json_payload(
                            raw_args, rewritten, text
                        )
                        calls_changed = True
                call_copy["function"] = fn_copy
                new_calls.append(call_copy)
            if calls_changed:
                update["tool_calls"] = new_calls

        blocks = (
            update.get("anthropic_content")
            if "anthropic_content" in update
            else response.anthropic_content
        )
        if isinstance(blocks, list) and blocks:
            rebuilt: list[Any] = []
            blocks_changed = False
            for block in blocks:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    rebuilt.append(block)
                    continue
                raw_input = block.get("input")
                text = self._tool_call_arguments_text(raw_input)
                if not text:
                    rebuilt.append(block)
                    continue
                rewritten, blocked = self._scan_output_text_cached(
                    text, result, cache, merged, scan=scan
                )
                if blocked:
                    result.response = self._blocked_output_response(
                        response, result.block_message or rewritten
                    )
                    return result
                if rewritten == text:
                    rebuilt.append(block)
                    continue
                updated_block = dict(block)
                updated_block["input"] = self._rewrite_json_payload(
                    raw_input, rewritten, text
                )
                rebuilt.append(updated_block)
                blocks_changed = True
            if blocks_changed:
                update["anthropic_content"] = rebuilt

        items = response.output_items
        if isinstance(items, list) and items:
            rebuilt_items: list[Any] = []
            items_changed = False
            for item in items:
                if not isinstance(item, dict):
                    rebuilt_items.append(item)
                    continue
                item_type = item.get("type")
                if item_type in {"function_call", "tool_search_call"}:
                    raw_args = item.get("arguments")
                    text = self._tool_call_arguments_text(raw_args)
                    if not text:
                        rebuilt_items.append(item)
                        continue
                    rewritten, blocked = self._scan_output_text_cached(
                        text, result, cache, merged, scan=scan
                    )
                    if blocked:
                        result.response = self._blocked_output_response(
                            response, result.block_message or rewritten
                        )
                        return result
                    if rewritten == text:
                        rebuilt_items.append(item)
                        continue
                    rebuilt_items.append(
                        {
                            **item,
                            "arguments": self._rewrite_json_payload(
                                raw_args, rewritten, text
                            ),
                        }
                    )
                    items_changed = True
                    continue
                if item_type == "reasoning":
                    summary = item.get("summary")
                    if not isinstance(summary, list):
                        rebuilt_items.append(item)
                        continue
                    new_summary: list[Any] = []
                    summary_changed = False
                    for part in summary:
                        if not isinstance(part, dict) or not isinstance(part.get("text"), str):
                            new_summary.append(part)
                            continue
                        original = part["text"]
                        if not original:
                            new_summary.append(part)
                            continue
                        rewritten, blocked = self._scan_output_text_cached(
                            original, result, cache, merged, scan=scan
                        )
                        if blocked:
                            result.response = self._blocked_output_response(
                                response, result.block_message or rewritten
                            )
                            return result
                        if rewritten == original:
                            new_summary.append(part)
                            continue
                        new_summary.append({**part, "text": rewritten})
                        summary_changed = True
                    if summary_changed:
                        rebuilt_items.append({**item, "summary": new_summary})
                        items_changed = True
                    else:
                        rebuilt_items.append(item)
                    continue
                rebuilt_items.append(item)
            if items_changed:
                update["output_items"] = rebuilt_items

        if not update:
            if result.response is None:
                result.response = response
            return result
        base = result.response if result.response is not None else response
        result.response = base.model_copy(update=update)
        return result

    def _rewrite_text_blocks(
        self, blocks: list[dict[str, Any]], rewritten: str
    ) -> list[dict[str, Any]]:
        text_indexes = [
            index
            for index, block in enumerate(blocks)
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        if not text_indexes:
            return [*blocks, {"type": "text", "text": rewritten}]
        rebuilt: list[dict[str, Any]] = []
        placed = False
        for index, block in enumerate(blocks):
            if index in text_indexes:
                if not placed:
                    rebuilt.append({"type": "text", "text": rewritten})
                    placed = True
                continue
            rebuilt.append(dict(block) if isinstance(block, dict) else block)
        return rebuilt

    def _scan_signed_fields(
        self,
        blocks: list[Any] | None,
        result: GuardrailResult,
        scans: list[tuple[str, GuardrailResult]],
    ) -> tuple[list[dict[str, Any]] | None, bool]:
        if not isinstance(blocks, list) or not blocks:
            return (blocks if isinstance(blocks, list) else None), False
        rebuilt: list[dict[str, Any]] = []
        changed = False
        scan_iter = iter(scans)
        for block in blocks:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            field = "thinking" if block_type == "thinking" else (
                "content" if block_type == "compaction" else None
            )
            if field is None:
                rebuilt.append(block)
                continue
            original = block.get(field)
            if not isinstance(original, str) or not original:
                rebuilt.append(block)
                continue
            rewritten, scanned = next(scan_iter)
            self._merge_output_scan(result, scanned)
            if scanned.blocked or result.blocked:
                return None, True
            if rewritten == original:
                rebuilt.append(block)
                continue
            changed = True
            if block_type == "thinking":
                # A rewrite invalidates the provider signature; drop the block.
                continue
            updated = dict(block)
            updated[field] = rewritten
            updated.pop("signature", None)
            rebuilt.append(updated)
        return rebuilt, changed

    def _scan_incomplete_items(
        self,
        items: list[Any] | None,
        result: GuardrailResult,
        scans: list[tuple[str, GuardrailResult]],
    ) -> tuple[list[Any] | None, bool]:
        if not isinstance(items, list) or not items:
            return (items if isinstance(items, list) else None), False
        rebuilt: list[Any] = []
        changed = False
        scan_iter = iter(scans)
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("text"), str):
                rebuilt.append(item)
                continue
            rewritten, scanned = next(scan_iter)
            self._merge_output_scan(result, scanned)
            if scanned.blocked or result.blocked:
                return None, True
            if rewritten == item["text"]:
                rebuilt.append(item)
                continue
            changed = True
            rebuilt.append({**item, "text": rewritten})
        return rebuilt, changed

    def _signed_and_incomplete_texts(self, response: InternalResponse) -> tuple[list[str], list[str]]:
        signed: list[str] = []
        for block in response.anthropic_content or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "thinking" and isinstance(block.get("thinking"), str):
                if block["thinking"]:
                    signed.append(block["thinking"])
            elif block.get("type") == "compaction" and isinstance(block.get("content"), str):
                if block["content"]:
                    signed.append(block["content"])
        incomplete: list[str] = []
        for item in response.incomplete_content or []:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                incomplete.append(item["text"])
        return signed, incomplete

    def _assemble_output_response(
        self,
        response: InternalResponse,
        original: str,
        rewritten: str,
        result: GuardrailResult,
        signed_scans: list[tuple[str, GuardrailResult]],
        incomplete_scans: list[tuple[str, GuardrailResult]],
    ) -> GuardrailResult:
        if result.blocked:
            result.response = self._blocked_output_response(
                response, result.block_message or rewritten
            )
            return result
        blocks, signed_changed = self._scan_signed_fields(
            response.anthropic_content, result, signed_scans
        )
        if result.blocked:
            result.response = self._blocked_output_response(
                response, result.block_message or self.block_message
            )
            return result
        incomplete, incomplete_changed = self._scan_incomplete_items(
            response.incomplete_content, result, incomplete_scans
        )
        if result.blocked:
            result.response = self._blocked_output_response(
                response, result.block_message or self.block_message
            )
            return result
        text_changed = rewritten != original
        if text_changed and isinstance(blocks, list) and blocks:
            blocks = self._rewrite_text_blocks(blocks, rewritten)
            signed_changed = True
        if not text_changed and not signed_changed and not incomplete_changed:
            result.response = response
            return result
        update: dict[str, Any] = {}
        if text_changed:
            update["content"] = rewritten
        if signed_changed:
            update["anthropic_content"] = blocks
        if incomplete_changed:
            update["incomplete_content"] = incomplete
        result.response = response.model_copy(update=update)
        return result

    def _finish_output_check(
        self,
        response: InternalResponse,
        original: str,
        rewritten: str,
        result: GuardrailResult,
    ) -> GuardrailResult:
        signed, incomplete = self._signed_and_incomplete_texts(response)
        signed_scans = [self.check_output_text(text) for text in signed]
        incomplete_scans = [self.check_output_text(text) for text in incomplete]
        assembled = self._assemble_output_response(
            response, original, rewritten, result, signed_scans, incomplete_scans
        )
        if assembled.blocked:
            return assembled
        cache: dict[str, tuple[str, GuardrailResult]] = {
            original: (rewritten, result),
        }
        merged = {original, *signed, *incomplete}
        for text, scanned in zip(signed, signed_scans):
            cache.setdefault(text, scanned)
        for text, scanned in zip(incomplete, incomplete_scans):
            cache.setdefault(text, scanned)
        target = assembled.response if assembled.response is not None else response
        return self._scan_extra_output_fields(
            target, assembled, cache, merged, scan=self.check_output_text
        )

    async def _finish_output_check_async(
        self,
        response: InternalResponse,
        original: str,
        rewritten: str,
        result: GuardrailResult,
    ) -> GuardrailResult:
        signed, incomplete = self._signed_and_incomplete_texts(response)
        signed_scans = [await self.check_output_text_async(text) for text in signed]
        incomplete_scans = [await self.check_output_text_async(text) for text in incomplete]
        assembled = self._assemble_output_response(
            response, original, rewritten, result, signed_scans, incomplete_scans
        )
        if assembled.blocked:
            return assembled
        cache: dict[str, tuple[str, GuardrailResult]] = {
            original: (rewritten, result),
        }
        merged = {original, *signed, *incomplete}
        for text, scanned in zip(signed, signed_scans):
            cache.setdefault(text, scanned)
        for text, scanned in zip(incomplete, incomplete_scans):
            cache.setdefault(text, scanned)

        pending: dict[str, tuple[str, GuardrailResult]] = {}

        async def fill(text: str) -> None:
            if text and text not in cache and text not in pending:
                pending[text] = await self.check_output_text_async(text)

        target = assembled.response if assembled.response is not None else response
        reasoning = target.reasoning_content
        if isinstance(reasoning, str) and reasoning:
            await fill(reasoning)
        for call in target.tool_calls or []:
            if isinstance(call, dict) and isinstance(call.get("function"), dict):
                await fill(self._tool_call_arguments_text(call["function"].get("arguments")))
        for block in target.anthropic_content or []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                await fill(self._tool_call_arguments_text(block.get("input")))
        for item in target.output_items or []:
            if not isinstance(item, dict):
                continue
            if item.get("type") in {"function_call", "tool_search_call"}:
                await fill(self._tool_call_arguments_text(item.get("arguments")))
            elif item.get("type") == "reasoning":
                for part in item.get("summary") or []:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        await fill(part["text"])
        cache.update(pending)

        def scan_cached(text: str) -> tuple[str, GuardrailResult]:
            if text in cache:
                return cache[text]
            scanned = self.check_output_text(text)
            cache[text] = scanned
            return scanned

        return self._scan_extra_output_fields(
            target, assembled, cache, merged, scan=scan_cached
        )

    def check_output_text(
        self, text: str, *, skip_decision: bool = False, stage: str = "output"
    ) -> tuple[str, GuardrailResult]:
        """Run the output rules over raw text. Returns (rewritten_text, result);
        a block returns `block_message` as the text."""
        result = GuardrailResult()
        if not self.enabled:
            return text, result
        rewritten = text
        for rule in self.output_rules:
            if rule.kind == "secret" or rule.name == "secrets":
                rewritten, blocked = _apply_secret_patterns(
                    rewritten,
                    stage=stage,
                    action=rule.action,
                    result=result,
                    rule=rule,
                )
                if blocked:
                    return self._mark_blocked(result, rule), result
            if rule.kind == "pii" or rule.name == "pii":
                scrubbed, counts = scrub_pii(rewritten)
                if counts:
                    hit = GuardrailHit(
                        stage=stage,
                        rule="pii",
                        action=rule.action,
                        detail=",".join(f"{k}:{v}" for k, v in counts.items()),
                        kind="pii",
                    )
                    result.hits.append(hit)
                    if rule.action == "block":
                        return self._mark_blocked(result, rule), result
                    if rule.action == "warn":
                        result.warning = "guardrail:pii"
                    if rule.action == "redact":
                        rewritten = scrubbed
            if rule.kind == "deny" and rule.pattern and re.search(rule.pattern, rewritten, re.I):
                hit = GuardrailHit(
                    stage=stage,
                    rule=rule.name,
                    action=rule.action,
                    detail=rule.pattern,
                    kind="deny",
                )
                result.hits.append(hit)
                if rule.action == "block":
                    return self._mark_blocked(result, rule), result
                if rule.action == "warn":
                    result.warning = f"guardrail:{rule.name}"
                if rule.action == "redact":
                    rewritten = re.sub(rule.pattern, "<redacted>", rewritten, flags=re.I)
            if rule.kind == "decision" and not skip_decision:
                hit = self._apply_decision_rule(rewritten, rule, stage=stage)
                if hit is None:
                    continue
                result.hits.append(hit)
                if hit.action == "block":
                    return self._mark_blocked(result, rule), result
                if hit.action == "warn":
                    suffix = ":backend" if hit.detail.startswith("backend:") else ""
                    result.warning = f"guardrail:{rule.name}{suffix}"
        return rewritten, result

    async def check_output_text_async(
        self, text: str, *, stage: str = "output"
    ) -> tuple[str, GuardrailResult]:
        """Async output path with decision rules offloaded (#1610)."""
        rewritten, result = self.check_output_text(text, skip_decision=True, stage=stage)
        if not self.enabled or result.blocked:
            return rewritten, result
        for rule in self.output_rules:
            if rule.kind != "decision":
                continue
            hit = await self._apply_decision_rule_async(rewritten, rule, stage=stage)
            if hit is None:
                continue
            result.hits.append(hit)
            if hit.action == "block":
                return self._mark_blocked(result, rule), result
            if hit.action == "warn":
                suffix = ":backend" if hit.detail.startswith("backend:") else ""
                result.warning = f"guardrail:{rule.name}{suffix}"
        return rewritten, result


@dataclass
class StreamScanRelease:
    """Text safe to emit now from an incremental output scan."""

    text: str = ""
    blocked: bool = False
    hits: list[GuardrailHit] = field(default_factory=list)
    warning: str | None = None


@dataclass
class IncrementalOutputScanner:
    """Scan streamed output with a trailing holdback so spans across chunks are caught.

    Holds the last `holdback` characters of the rewritten buffer before release.
    On block, `text` is the engine `block_message` (once) and further pushes stay blocked.
    """

    engine: GuardrailEngine
    holdback: int = 256
    _raw: str = field(default="", init=False, repr=False)
    _emitted_len: int = field(default=0, init=False, repr=False)
    _blocked: bool = field(default=False, init=False, repr=False)
    _hits: list[GuardrailHit] = field(default_factory=list, init=False, repr=False)
    _warning: str | None = field(default=None, init=False, repr=False)
    _scanned: str = field(default="", init=False, repr=False)
    _block_emitted: bool = field(default=False, init=False, repr=False)

    def push(self, chunk: str) -> StreamScanRelease:
        if self._blocked:
            return StreamScanRelease(blocked=True, hits=list(self._hits), warning=self._warning)
        if not chunk:
            return StreamScanRelease(hits=list(self._hits), warning=self._warning)
        self._raw += chunk
        return self._release(final=False)

    def flush(self) -> StreamScanRelease:
        if self._blocked:
            if not self._block_emitted:
                self._block_emitted = True
                return StreamScanRelease(
                    text=self.engine.block_message,
                    blocked=True,
                    hits=list(self._hits),
                    warning=self._warning,
                )
            return StreamScanRelease(blocked=True, hits=list(self._hits), warning=self._warning)
        return self._release(final=True)

    @property
    def scanned_text(self) -> str:
        return self._scanned

    @property
    def hits(self) -> list[GuardrailHit]:
        return list(self._hits)

    @property
    def warning(self) -> str | None:
        return self._warning

    @property
    def blocked(self) -> bool:
        return self._blocked

    def _release(self, *, final: bool) -> StreamScanRelease:
        # Defer kind=decision until the final flush so each stream does one
        # predicate call instead of one per chunk (#1610).
        rewritten, result = self.engine.check_output_text(
            self._raw, skip_decision=not final
        )
        if result.hits:
            # Keep first-seen hits; avoid duplicates on every push.
            seen = {(h.stage, h.rule, h.action, h.detail) for h in self._hits}
            for hit in result.hits:
                key = (hit.stage, hit.rule, hit.action, hit.detail)
                if key not in seen:
                    self._hits.append(hit)
                    seen.add(key)
        if result.warning:
            self._warning = result.warning
        if result.blocked:
            self._blocked = True
            self._scanned = rewritten  # block_message
            if self._block_emitted:
                return StreamScanRelease(
                    blocked=True, hits=list(self._hits), warning=self._warning
                )
            self._block_emitted = True
            # Drop any previously released prefix from the client's view of record;
            # cache stores the block message only.
            self._emitted_len = len(rewritten)
            return StreamScanRelease(
                text=rewritten,
                blocked=True,
                hits=list(self._hits),
                warning=self._warning,
            )
        self._scanned = rewritten
        holdback = max(0, int(self.holdback))
        if final:
            safe_len = len(rewritten)
        else:
            safe_len = max(0, len(rewritten) - holdback)
        if safe_len < self._emitted_len:
            # Redaction shortened earlier text; wait for flush to reconcile.
            safe_len = self._emitted_len
        to_emit = rewritten[self._emitted_len : safe_len]
        self._emitted_len = safe_len
        return StreamScanRelease(
            text=to_emit,
            blocked=False,
            hits=list(self._hits),
            warning=self._warning,
        )


def engine_from_settings(settings: Any) -> GuardrailEngine | None:
    return engine_from_block(getattr(settings, "guardrails", None), settings=settings)


# Virtual key / team metadata field naming a `guardrails.profiles` entry (#1548).
PROFILE_METADATA_FIELD = "guardrail_profile"


def profile_engines_from_settings(settings: Any) -> dict[str, GuardrailEngine | None]:
    """Build one engine per `guardrails.profiles.<name>` (#1548).

    Independent of the global block's `enabled`, so tenants can opt in while
    the default stays off. A profile with `enabled: false` maps to None: bound
    tenants are exempt rather than falling back to the global engine.
    """
    block = getattr(settings, "guardrails", None)
    profiles = getattr(block, "profiles", None) or {}
    return {
        str(name): engine_from_block(profile, settings=settings)
        for name, profile in profiles.items()
    }


def profile_name_from_metadata(metadata: Any) -> str | None:
    if not isinstance(metadata, dict):
        return None
    raw = metadata.get(PROFILE_METADATA_FIELD)
    if not isinstance(raw, str):
        return None
    return raw.strip() or None


def resolve_profile_name(key_metadata: Any, team_metadata: Any) -> str | None:
    """Key binding wins over team binding; None means use the global engine."""
    return profile_name_from_metadata(key_metadata) or profile_name_from_metadata(team_metadata)


def validate_profile_name(name: Any, settings: Any) -> str | None:
    """Normalise a binding; unknown names raise so misconfiguration fails loudly."""
    text = str(name or "").strip()
    if not text:
        return None
    known = getattr(getattr(settings, "guardrails", None), "profiles", None) or {}
    if text not in known:
        declared = ", ".join(sorted(known)) or "none declared"
        raise ValueError(
            f"unknown guardrail profile {text!r} (guardrails.profiles: {declared})"
        )
    return text


def bound_profile_name(request: Any) -> str | None:
    """Profile the auth layer stamped on ``request.meta`` (key → team)."""
    meta = getattr(request, "meta", None)
    name = str(getattr(meta, PROFILE_METADATA_FIELD, None) or "").strip()
    return name or None


def engine_for_request(
    base: GuardrailEngine | None,
    profiles: dict[str, GuardrailEngine | None] | None,
    request: Any,
) -> GuardrailEngine | None:
    """Per-request engine: the bound profile when declared, else the global one.

    An unknown profile name keeps the global engine so a renamed profile never
    silently drops coverage; the router logs the miss once per request.
    """
    name = bound_profile_name(request)
    if name is None or name not in (profiles or {}):
        return base
    return (profiles or {})[name]


def _rule_from_settings(row: Any) -> GuardrailRule:
    kind = str(getattr(row, "kind", None) or "deny")
    on_error_raw = str(getattr(row, "on_error", None) or "warn").strip().lower()
    on_error: OnError = "block" if on_error_raw == "block" else "warn"
    threshold_raw = getattr(row, "threshold", 0.5)
    try:
        threshold = float(threshold_raw)
    except (TypeError, ValueError):
        threshold = 0.5
    threshold = max(0.0, min(1.0, threshold))
    timeout_raw = getattr(row, "timeout_seconds", None)
    timeout_seconds: float | None
    if timeout_raw is None:
        timeout_seconds = None
    else:
        try:
            timeout_seconds = max(0.1, float(timeout_raw))
        except (TypeError, ValueError):
            timeout_seconds = None
    raw_message = getattr(row, "message", None)
    message: str | None
    if isinstance(raw_message, str):
        stripped = raw_message.strip()
        message = stripped[:512] if stripped else None
    else:
        message = None
    return GuardrailRule(
        name=row.name,
        pattern=row.pattern,
        action=row.action,  # type: ignore[arg-type]
        kind=kind,  # type: ignore[arg-type]
        statement=getattr(row, "statement", None),
        threshold=threshold,
        model=getattr(row, "model", None),
        on_error=on_error,
        timeout_seconds=timeout_seconds,
        message=message,
    )


def engine_from_block(block: Any, *, settings: Any = None) -> GuardrailEngine | None:
    """Build an engine from any `GuardrailSettings`-shaped block (chat or MCP)."""
    if block is None or not getattr(block, "enabled", False):
        return None
    input_rules = [_rule_from_settings(r) for r in (block.input_rules or [])]
    output_rules = [_rule_from_settings(r) for r in (block.output_rules or [])]
    # Sensible defaults when enabled with empty rule lists.
    if not output_rules:
        output_rules = [
            GuardrailRule(name="secrets", kind="secret", action="redact"),
            GuardrailRule(name="pii", kind="pii", action="redact"),
        ]
    stream_mode = getattr(block, "stream_mode", "buffered") or "buffered"
    holdback = int(getattr(block, "stream_holdback_chars", 256) or 256)
    scan_tool = bool(getattr(block, "scan_tool_results", False))
    scan_system = bool(getattr(block, "scan_system", False))
    log_blocked = bool(getattr(block, "log_blocked_content", False))
    allow_provisional = bool(getattr(block, "allow_provisional_providers", True))
    allow_safety_retention = getattr(block, "allow_safety_retention_openai", None)
    allow_safety_retention_google = getattr(block, "allow_safety_retention_google", None)
    allow_safety_retention_other = getattr(block, "allow_safety_retention_other", None)
    return GuardrailEngine(
        enabled=True,
        input_rules=input_rules,
        output_rules=output_rules,
        max_prompt_chars=int(block.max_prompt_chars or 0),
        injection_action=block.injection_action,  # type: ignore[arg-type]
        block_message=block.block_message or GuardrailEngine.block_message,
        stream_mode=stream_mode,  # type: ignore[arg-type]
        stream_holdback_chars=max(0, holdback),
        scan_tool_results=scan_tool,
        scan_system=scan_system,
        log_blocked_content=log_blocked,
        allow_provisional_providers=allow_provisional,
        allow_safety_retention_openai=allow_safety_retention,
        allow_safety_retention_google=allow_safety_retention_google,
        allow_safety_retention_other=allow_safety_retention_other,
        settings=settings,
    )


def blocked_response(request: InternalRequest, message: str) -> InternalResponse:
    from daari.gateway.internal import DaariMeta

    return InternalResponse(
        content=message,
        model=request.model,
        daari_meta=DaariMeta(
            tier="guardrail",
            executor="guardrail",
            provider_id="guardrail",
            latency_ms=0,
            warning="guardrail_blocked",
        ),
    )


@dataclass
class EndpointTextPolicy:
    """Outcome of applying guardrails to a modality-endpoint string (#1059)."""

    text: str
    blocked: bool = False
    block_message: str = ""
    warning: str | None = None
    hits: list[GuardrailHit] = field(default_factory=list)


def _record_endpoint_guardrail_hits(
    hits: list[GuardrailHit],
    *,
    warning: str | None,
    metrics: Any = None,
    text: str | None = None,
    log_blocked_content: bool = False,
) -> None:
    from daari.gateway.request_log import log_gateway_event

    for hit in hits:
        payload: dict[str, Any] = {
            "stage": hit.stage,
            "rule": hit.rule,
            "action": hit.action,
            "detail": hit.detail,
        }
        if text is not None:
            content = format_blocked_content_for_log(
                text, enabled=log_blocked_content, action=hit.action
            )
            if content is not None:
                payload["content"] = content
        log_gateway_event("guardrail", payload)
        if metrics is not None and hasattr(metrics, "record_guardrail"):
            metrics.record_guardrail(hit.action, kind=getattr(hit, "kind", None) or "deny")
    if warning:
        log_gateway_event("guardrail_warning", {"warning": warning})


def apply_endpoint_input_policy(
    text: str,
    engine: GuardrailEngine | None,
    *,
    metrics: Any = None,
) -> EndpointTextPolicy:
    """Apply configured input guardrails to modality-endpoint text.

    Short-circuits when the engine is missing or disabled so hot paths stay free.
    """
    if engine is None or not getattr(engine, "enabled", False):
        return EndpointTextPolicy(text=text)
    result = engine.check_input_text(text)
    if result.hits or result.warning:
        _record_endpoint_guardrail_hits(
            result.hits,
            warning=result.warning,
            metrics=metrics,
            text=text,
            log_blocked_content=bool(getattr(engine, "log_blocked_content", False)),
        )
    if result.blocked:
        message = (
            result.block_message
            or engine.denial_message()
            or "Request blocked by daari guardrail."
        )
        return EndpointTextPolicy(
            text=text,
            blocked=True,
            block_message=message,
            warning=result.warning,
            hits=list(result.hits),
        )
    rewritten = result.rewritten if result.rewritten is not None else text
    return EndpointTextPolicy(
        text=rewritten,
        warning=result.warning,
        hits=list(result.hits),
    )


def apply_endpoint_output_policy(
    text: str,
    engine: GuardrailEngine | None,
    *,
    metrics: Any = None,
) -> EndpointTextPolicy:
    """Apply configured output guardrails to modality-endpoint text (e.g. ASR)."""
    if engine is None or not getattr(engine, "enabled", False):
        return EndpointTextPolicy(text=text)
    rewritten, result = engine.check_output_text(text)
    if result.hits or result.warning:
        _record_endpoint_guardrail_hits(
            result.hits,
            warning=result.warning,
            metrics=metrics,
            text=text,
            log_blocked_content=bool(getattr(engine, "log_blocked_content", False)),
        )
    if result.blocked:
        message = (
            result.block_message
            or rewritten
            or engine.denial_message()
            or "Request blocked by daari guardrail."
        )
        return EndpointTextPolicy(
            text=rewritten or message,
            blocked=True,
            block_message=message,
            warning=result.warning,
            hits=list(result.hits),
        )
    return EndpointTextPolicy(
        text=rewritten,
        warning=result.warning,
        hits=list(result.hits),
    )


def endpoint_guardrail_blocked_response(message: str) -> Any:
    """OpenAI-shaped 400 when a modality endpoint trips an input block."""
    from fastapi.responses import JSONResponse

    return JSONResponse(
        status_code=400,
        content={
            "error": {
                "type": "guardrail_blocked",
                "code": "guardrail_blocked",
                "message": message,
            }
        },
    )


def router_guardrails(ctx: Any) -> GuardrailEngine | None:
    """Resolve the chat GuardrailEngine from an AppContext / router."""
    router = getattr(ctx, "router", None)
    engine = getattr(router, "guardrails", None) if router is not None else None
    if engine is not None and getattr(engine, "enabled", False):
        return engine
    return None

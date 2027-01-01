"""Output guardrails must scan tool-call arguments, tool_use input, and reasoning (#2837)."""

from __future__ import annotations

import json

from daari.gateway.guardrails import GuardrailEngine, GuardrailRule, engine_from_settings
from daari.gateway.internal import DaariMeta, InternalResponse
from daari.config.settings import Settings

SECRET = "AKIAIOSFODNN7EXAMPLE"
ARGS = json.dumps({"token": SECRET, "path": "a.py"})
CALL = {
    "id": "call_1",
    "type": "function",
    "function": {"name": "read_file", "arguments": ARGS},
}


def _engine(action: str = "redact") -> GuardrailEngine:
    return GuardrailEngine(
        enabled=True,
        output_rules=[GuardrailRule(name="secrets", kind="secret", action=action)],
        block_message="Blocked by policy.",
    )


def _response(**kwargs) -> InternalResponse:
    payload = {
        "content": "",
        "model": "llama3.2:3b",
        "daari_meta": DaariMeta(tier="L3", executor="ollama", provider_id="ollama"),
        "tool_calls": [dict(CALL, function=dict(CALL["function"]))],
        "finish_reason": "tool_calls",
    }
    payload.update(kwargs)
    return InternalResponse(**payload)


def _args_blob(response: InternalResponse) -> str:
    parts: list[str] = []
    for call in response.tool_calls or []:
        if isinstance(call, dict):
            function = call.get("function") or {}
            parts.append(str(function.get("arguments") or ""))
    for block in response.anthropic_content or []:
        if isinstance(block, dict) and block.get("type") == "tool_use":
            parts.append(json.dumps(block.get("input")))
    for item in response.output_items or []:
        if isinstance(item, dict) and item.get("type") in {"function_call", "tool_search_call"}:
            parts.append(str(item.get("arguments") or ""))
    if response.reasoning_content:
        parts.append(response.reasoning_content)
    return "".join(parts)


class TestCheckOutputScansToolAndReasoning:
    def test_redact_rewrites_tool_call_arguments_and_keeps_json(self):
        result = _engine().check_output(_response())
        assert result.response is not None
        blob = _args_blob(result.response)
        assert SECRET not in blob
        assert "<aws_key>" in blob
        parsed = json.loads(result.response.tool_calls[0]["function"]["arguments"])
        assert parsed["path"] == "a.py"
        assert parsed["token"] == "<aws_key>"

    def test_block_does_not_deliver_original_tool_arguments(self):
        result = _engine("block").check_output(_response())
        assert result.blocked
        assert result.response is not None
        assert result.response.content == "Blocked by policy."
        assert not result.response.tool_calls
        assert SECRET not in _args_blob(result.response)

    def test_anthropic_tool_use_input_is_scanned(self):
        response = _response(
            tool_calls=None,
            anthropic_content=[
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "read_file",
                    "input": {"token": SECRET},
                }
            ],
        )
        result = _engine().check_output(response)
        assert result.response is not None
        blob = _args_blob(result.response)
        assert SECRET not in blob
        assert "<aws_key>" in blob
        tool = next(
            block
            for block in result.response.anthropic_content or []
            if isinstance(block, dict) and block.get("type") == "tool_use"
        )
        assert isinstance(tool["input"], dict)
        assert tool["input"]["token"] == "<aws_key>"

    def test_responses_function_call_arguments_are_scanned(self):
        response = _response(
            tool_calls=None,
            output_items=[
                {
                    "type": "function_call",
                    "id": "fc_1",
                    "call_id": "call_1",
                    "name": "read_file",
                    "arguments": ARGS,
                    "status": "completed",
                }
            ],
        )
        result = _engine().check_output(response)
        assert result.response is not None
        blob = _args_blob(result.response)
        assert SECRET not in blob
        assert "<aws_key>" in blob
        json.loads(result.response.output_items[0]["arguments"])

    def test_reasoning_content_secret_is_redacted(self):
        response = _response(tool_calls=None, content="ok", reasoning_content=f"use {SECRET}")
        result = _engine().check_output(response)
        assert result.response is not None
        assert SECRET not in (result.response.reasoning_content or "")
        assert "<aws_key>" in (result.response.reasoning_content or "")

    def test_signed_thinking_rewrite_still_drops_the_block(self):
        response = _response(
            tool_calls=None,
            content="ok",
            anthropic_content=[
                {"type": "thinking", "thinking": f"use {SECRET}", "signature": "sig_leak"},
                {"type": "text", "text": "ok"},
            ],
        )
        result = _engine().check_output(response)
        assert result.response is not None
        delivered = json.dumps(result.response.anthropic_content)
        assert SECRET not in delivered
        assert "sig_leak" not in delivered

    def test_default_secret_rules_fire_on_tool_arguments(self):
        settings = Settings.model_validate(
            {"guardrails": {"enabled": True, "output_rules": []}}
        )
        engine = engine_from_settings(settings)
        assert engine is not None
        result = engine.check_output(_response())
        assert result.response is not None
        assert SECRET not in _args_blob(result.response)
        assert "<aws_key>" in _args_blob(result.response)

    def test_tool_argument_hit_is_recorded_once(self):
        result = _engine().check_output(_response())
        secret_hits = [hit for hit in result.hits if hit.kind == "secret"]
        assert len(secret_hits) == 1


def test_guardrails_guide_covers_tool_call_streams():
    from pathlib import Path

    text = Path("docs/developer/guides/features/guardrails.md").read_text(encoding="utf-8")
    assert "Tool-call streams remain outside this coverage." not in text
    assert "tool" in text.lower()

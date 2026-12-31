"""Output guardrails must rewrite echoed Anthropic content blocks (#2830)."""

from __future__ import annotations

import pytest

from daari.gateway.guardrails import GuardrailEngine, GuardrailRule
from daari.gateway.internal import DaariMeta, InternalResponse

SECRET = "AKIAIOSFODNN7EXAMPLE"
THINKING = {"type": "thinking", "thinking": "plan the call", "signature": "sig_keep"}
COMPACTION = {"type": "compaction", "content": f"session used {SECRET}"}
TEXT = {"type": "text", "text": f"here is {SECRET}"}


def _engine(action: str = "redact") -> GuardrailEngine:
    return GuardrailEngine(
        enabled=True,
        output_rules=[GuardrailRule(name="secrets", kind="secret", action=action)],
        block_message="Blocked by policy.",
    )


def _response(**kwargs) -> InternalResponse:
    payload = {
        "content": TEXT["text"],
        "model": "claude-sonnet-5-6",
        "daari_meta": DaariMeta(tier="L6", executor="frontier", provider_id="anthropic"),
        "anthropic_content": [dict(THINKING), dict(TEXT)],
    }
    payload.update(kwargs)
    return InternalResponse(**payload)


def _delivered_text(blocks) -> str:
    parts = []
    for block in blocks or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            parts.append(block.get("text") or "")
        elif block.get("type") == "thinking":
            parts.append(block.get("thinking") or "")
        elif block.get("type") == "compaction":
            parts.append(str(block.get("content") or ""))
    return "".join(parts)


class TestCheckOutputRewritesEchoedBlocks:
    def test_redact_rewrites_text_blocks_and_keeps_unchanged_thinking(self):
        result = _engine().check_output(_response())
        assert result.response is not None
        blocks = result.response.anthropic_content
        assert SECRET not in _delivered_text(blocks)
        assert "<aws_key>" in _delivered_text(blocks)
        assert any(
            isinstance(block, dict)
            and block.get("type") == "thinking"
            and block.get("signature") == "sig_keep"
            for block in blocks or []
        )

    def test_block_clears_echoed_provider_blocks(self):
        result = _engine("block").check_output(_response())
        assert result.blocked
        assert result.response is not None
        assert result.response.content == "Blocked by policy."
        assert not result.response.anthropic_content
        assert SECRET not in _delivered_text(result.response.anthropic_content)

    def test_thinking_secret_is_dropped_or_replaced(self):
        response = _response(
            content="ok",
            anthropic_content=[
                {"type": "thinking", "thinking": f"use {SECRET}", "signature": "sig_leak"},
                {"type": "text", "text": "ok"},
            ],
        )
        result = _engine().check_output(response)
        assert result.response is not None
        delivered = _delivered_text(result.response.anthropic_content)
        assert SECRET not in delivered
        assert "sig_leak" not in str(result.response.anthropic_content)

    def test_compaction_summary_is_scanned(self):
        response = _response(
            content="done",
            anthropic_content=[dict(COMPACTION), {"type": "text", "text": "done"}],
        )
        result = _engine().check_output(response)
        assert result.response is not None
        assert SECRET not in _delivered_text(result.response.anthropic_content)
        assert "<aws_key>" in _delivered_text(result.response.anthropic_content)

    def test_incomplete_content_is_scanned(self):
        response = _response(
            content="partial",
            anthropic_content=[dict(THINKING), {"type": "text", "text": "partial"}],
            incomplete_content=[{"type": "incomplete_text", "text": f"next {SECRET}"}],
        )
        result = _engine().check_output(response)
        assert result.response is not None
        incomplete = result.response.incomplete_content or []
        blob = "".join(str(item.get("text") or "") for item in incomplete if isinstance(item, dict))
        assert SECRET not in blob
        assert "<aws_key>" in blob

    def test_no_rewrite_keeps_provider_blocks_identical(self):
        blocks = [dict(THINKING), {"type": "text", "text": "safe answer"}]
        response = _response(content="safe answer", anthropic_content=blocks)
        result = _engine().check_output(response)
        assert result.response is response
        assert result.response.anthropic_content == [
            dict(THINKING),
            {"type": "text", "text": "safe answer"},
        ]

    @pytest.mark.asyncio
    async def test_async_redact_rewrites_text_blocks(self):
        result = await _engine().check_output_async(_response())
        assert result.response is not None
        assert SECRET not in _delivered_text(result.response.anthropic_content)
        assert "<aws_key>" in _delivered_text(result.response.anthropic_content)

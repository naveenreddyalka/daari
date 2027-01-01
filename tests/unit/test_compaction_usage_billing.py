"""Bill Anthropic compaction ``usage.iterations`` (#2831).

Top-level Anthropic usage excludes compaction-pass tokens. The invoice sums
``usage.iterations``; daari must bill that difference on the ledger path.
"""

from __future__ import annotations

import httpx
import pytest

from daari.gateway.internal import InternalRequest, Message
from daari.gateway.provider_prefs import usage_cost_and_cache
from daari.observability.tokens import openai_token_usage
from daari.pricing import cost_usd
from daari.router.frontier import (
    FrontierExecutor,
    _remember_anthropic_stream_usage,
)


THRESHOLD_USAGE = {
    "input_tokens": 23000,
    "output_tokens": 1000,
    "iterations": [
        {"type": "compaction", "input_tokens": 180000, "output_tokens": 3500},
        {"type": "message", "input_tokens": 23000, "output_tokens": 1000},
    ],
}

ON_DEMAND_USAGE = {
    "input_tokens": 0,
    "output_tokens": 0,
    "cache_read_input_tokens": 0,
    "cache_creation_input_tokens": 0,
    "iterations": [
        {
            "type": "compaction",
            "input_tokens": 180000,
            "output_tokens": 3500,
            "cache_read_input_tokens": 40000,
            "cache_creation_input_tokens": 2000,
        }
    ],
}


def _request() -> InternalRequest:
    return InternalRequest(messages=[Message(role="user", content="compact please")], model="daari")


def test_threshold_compaction_bills_iteration_difference():
    """Summed iterations exceed top-level usage; the extra tokens are billed."""
    inp, out, estimated = openai_token_usage(
        {"usage": THRESHOLD_USAGE}, prompt_chars=10, content="x"
    )
    assert estimated is False
    assert inp == 203000
    assert out == 4500


def test_on_demand_zero_toplevel_bills_compaction_iteration_tokens():
    inp, out, estimated = openai_token_usage(
        {"usage": ON_DEMAND_USAGE}, prompt_chars=10, content=""
    )
    assert estimated is False
    assert inp == 180000
    assert out == 3500


def test_on_demand_zero_toplevel_bills_iteration_cache_dims():
    _cost, cached, write = usage_cost_and_cache({"usage": ON_DEMAND_USAGE})
    assert cached == 40000
    assert write == 2000


def test_no_iterations_fast_path_keeps_toplevel_usage():
    payload = {"usage": {"input_tokens": 120, "output_tokens": 34}}
    assert openai_token_usage(payload, prompt_chars=10, content="x") == (120, 34, False)
    cost, cached, write = usage_cost_and_cache(
        {
            "usage": {
                "input_tokens": 120,
                "output_tokens": 34,
                "cache_read_input_tokens": 10,
                "cache_creation_input_tokens": 4,
            }
        }
    )
    assert cost is None
    assert cached == 10
    assert write == 4


def test_matching_message_iteration_does_not_double_bill():
    """Re-applying a prior compaction block leaves top-level usage accurate."""
    payload = {
        "usage": {
            "input_tokens": 23000,
            "output_tokens": 1000,
            "iterations": [
                {"type": "message", "input_tokens": 23000, "output_tokens": 1000},
            ],
        }
    }
    assert openai_token_usage(payload, prompt_chars=10, content="x") == (23000, 1000, False)


@pytest.mark.asyncio
async def test_frontier_execute_meters_threshold_compaction_into_meta():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "done"}],
                "stop_reason": "end_turn",
                "usage": THRESHOLD_USAGE,
            },
        )

    executor = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4-0",
        api_key="sk-ant-test",
        provider="anthropic",
        transport=httpx.MockTransport(handler),
    )
    response = await executor.execute(_request(), escalated_from="L3", local_confidence=0.1)
    assert response.daari_meta.input_tokens == 203000
    assert response.daari_meta.output_tokens == 4500
    assert response.anthropic_usage_iterations == THRESHOLD_USAGE["iterations"]
    from daari.config.settings import Settings

    billed = cost_usd(
        "claude-sonnet-4-0",
        203000,
        4500,
        Settings().pricing,
        fallback_per_1k=0.002,
    )
    top_only = cost_usd(
        "claude-sonnet-4-0",
        23000,
        1000,
        Settings().pricing,
        fallback_per_1k=0.002,
    )
    assert billed > top_only


@pytest.mark.asyncio
async def test_frontier_execute_meters_on_demand_cache_dims():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "content": [{"type": "compaction", "content": "summary"}],
                "stop_reason": "compaction",
                "usage": ON_DEMAND_USAGE,
            },
        )

    executor = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4-0",
        api_key="sk-ant-test",
        provider="anthropic",
        transport=httpx.MockTransport(handler),
    )
    response = await executor.execute(_request(), escalated_from="L3", local_confidence=0.1)
    assert response.daari_meta.input_tokens == 180000
    assert response.daari_meta.output_tokens == 3500
    assert response.daari_meta.cached_tokens == 40000
    assert response.daari_meta.cache_write_tokens == 2000
    assert response.anthropic_usage_iterations == ON_DEMAND_USAGE["iterations"]


def test_stream_usage_remember_bills_compaction_iterations():
    executor = FrontierExecutor(
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4-0",
        api_key="sk-ant-test",
        provider="anthropic",
    )
    executor.last_stream_input_tokens = None
    executor.last_stream_output_tokens = None
    executor.last_stream_cached_tokens = None
    executor.last_stream_cache_write_tokens = None
    executor.last_stream_usage_speed = None
    executor.last_stream_usage_inference_geo = None
    _remember_anthropic_stream_usage(
        executor,
        {
            "type": "message_start",
            "message": {"usage": {"input_tokens": 0, "output_tokens": 0}},
        },
    )
    _remember_anthropic_stream_usage(
        executor,
        {"type": "message_delta", "usage": ON_DEMAND_USAGE},
    )
    assert executor.last_stream_input_tokens == 180000
    assert executor.last_stream_output_tokens == 3500
    assert executor.last_stream_cached_tokens == 40000
    assert executor.last_stream_cache_write_tokens == 2000

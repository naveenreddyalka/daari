"""GPT-6.2 chat-leg system→developer for prompt cache (#2385)."""

from __future__ import annotations

from daari.gateway.internal import InternalRequest, Message
from daari.gateway.sampling import SamplingParams
from daari.router.frontier import FrontierExecutor
from daari.router.param_compat import (
    FrontierParamCompat,
    lookup_frontier_param_compat,
    merged_frontier_param_compat_table,
)


def test_param_compat_declares_system_as_developer_for_gpt_6_2():
    for model in ("gpt-6.2-astra", "gpt-6.2-sol", "openai.gpt-6.2-sol-20261117"):
        entry = lookup_frontier_param_compat(model)
        assert entry is not None
        assert entry.system_as_developer is True
    for model in ("gpt-6.1-sol", "gpt-6-astra", "gpt-5.6-sol"):
        entry = lookup_frontier_param_compat(model)
        if entry is not None:
            assert entry.system_as_developer is False


def test_operator_param_compat_can_enable_system_as_developer():
    table = merged_frontier_param_compat_table(
        {"gpt-4o-mini": {"system_as_developer": True}}
    )
    entry = lookup_frontier_param_compat("gpt-4o-mini", table=table)
    assert entry is not None
    assert entry.system_as_developer is True


def test_chat_payload_converts_system_to_developer_on_gpt_6_2():
    request = InternalRequest(
        messages=[
            Message(role="system", content="stable policy"),
            Message(role="user", content="hello"),
        ],
        model="gpt-6.2-sol",
        sampling=SamplingParams(),
    )
    executor = FrontierExecutor(
        api_key="sk-test",
        base_url="https://api.openai.com/v1",
        default_model="gpt-6.2-sol",
        provider="openai",
    )
    payload = executor._openai_payload(request, stream=False)
    assert payload["messages"][0] == {"role": "developer", "content": "stable policy"}
    assert payload["messages"][1]["role"] == "user"
    assert all(m.get("role") != "system" for m in payload["messages"])


def test_chat_payload_keeps_system_on_pre_6_2():
    for model in ("gpt-6.1-sol", "gpt-5.6-sol"):
        request = InternalRequest(
            messages=[
                Message(role="system", content="stable"),
                Message(role="user", content="hi"),
            ],
            model=model,
            sampling=SamplingParams(),
        )
        executor = FrontierExecutor(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
            default_model=model,
            provider="openai",
        )
        payload = executor._openai_payload(request, stream=False)
        assert payload["messages"][0]["role"] == "system"


def test_conversion_composes_with_param_compat_sampler_strips():
    """GPT-6.2 strips temperature while still converting system→developer (#2374)."""
    request = InternalRequest(
        messages=[
            Message(role="system", content="policy"),
            Message(role="user", content="q"),
        ],
        model="gpt-6.2-astra",
        temperature=0.7,
        sampling=SamplingParams(top_p=0.9),
    )
    executor = FrontierExecutor(
        api_key="sk-test",
        base_url="https://api.openai.com/v1",
        default_model="gpt-6.2-astra",
        provider="openai",
    )
    payload = executor._openai_payload(request, stream=False)
    assert payload["messages"][0]["role"] == "developer"
    assert "temperature" not in payload
    assert "top_p" not in payload
    assert executor.last_param_compat is not None
    assert "temperature" in executor.last_param_compat.dropped_params


def test_messages_bridge_to_openai_6_2_uses_developer():
    """Anthropic Messages facade → OpenAI GPT-6.2 pin: same chat conversion."""
    request = InternalRequest(
        messages=[
            Message(role="system", content="You are helpful."),
            Message(role="user", content="ping"),
        ],
        model="gpt-6.2-astra",
        sampling=SamplingParams(max_tokens=64),
    )
    executor = FrontierExecutor(
        api_key="sk-test",
        base_url="https://api.openai.com/v1",
        default_model="gpt-6.2-astra",
        provider="openai",
    )
    # Non-Anthropic slot: Messages facade routes through _openai_payload.
    assert not executor._is_anthropic()
    payload = executor._openai_payload(request, stream=False)
    assert payload["messages"][0] == {
        "role": "developer",
        "content": "You are helpful.",
    }


def test_frontier_param_compat_dataclass_defaults():
    plain = FrontierParamCompat()
    assert plain.system_as_developer is False

"""GPT-6.2 store:false prompt-cache placement — leading developer, not trailing instructions (#2376)."""

from __future__ import annotations

from daari.gateway.internal import InternalRequest, Message, RequestMeta
from daari.gateway.sampling import SamplingParams
from daari.router.frontier import FrontierExecutor
from daari.router.openai_encrypted_reasoning import (
    messages_to_responses_input,
    wants_gpt_62_developer_cache_placement,
)


def test_wants_placement_for_gpt_6_2_family():
    assert wants_gpt_62_developer_cache_placement("gpt-6.2-astra") is True
    assert wants_gpt_62_developer_cache_placement("gpt-6.2-sol") is True
    assert wants_gpt_62_developer_cache_placement("openai.gpt-6.2-sol-20261117") is True
    assert wants_gpt_62_developer_cache_placement("gpt-6.1-sol") is False
    assert wants_gpt_62_developer_cache_placement("gpt-6-astra") is False
    assert wants_gpt_62_developer_cache_placement("gpt-4o") is False


def test_messages_to_responses_input_emits_leading_developer_when_requested():
    items = messages_to_responses_input(
        [
            Message(role="system", content="stable policy"),
            Message(role="user", content="hello"),
        ],
        system_as_developer=True,
    )
    assert items[0] == {"role": "developer", "content": "stable policy"}
    assert items[1] == {"role": "user", "content": "hello"}
    assert all(item.get("role") != "system" for item in items)


def test_messages_to_responses_input_preserves_developer_and_default_keeps_system():
    preserved = messages_to_responses_input(
        [Message(role="developer", content="already developer")],
        system_as_developer=True,
    )
    assert preserved[0]["role"] == "developer"

    legacy = messages_to_responses_input(
        [Message(role="system", content="legacy")],
        system_as_developer=False,
    )
    assert legacy[0] == {"role": "system", "content": "legacy"}


def test_openai_responses_payload_uses_developer_for_gpt_6_2():
    request = InternalRequest(
        messages=[
            Message(role="system", content="You are a long reusable system prompt."),
            Message(role="user", content="hi"),
        ],
        model="gpt-6.2-sol",
        sampling=SamplingParams(thinking={"type": "enabled"}),
    )
    executor = FrontierExecutor(
        api_key="sk-test",
        base_url="https://api.openai.com/v1",
        default_model="gpt-6.2-sol",
        provider="openai",
    )
    payload = executor._openai_responses_payload(request, stream=False)
    assert payload["store"] is False
    assert "instructions" not in payload
    assert payload["input"][0] == {
        "role": "developer",
        "content": "You are a long reusable system prompt.",
    }
    assert payload["input"][1]["role"] == "user"


def test_openai_responses_payload_keeps_system_for_pre_6_2():
    request = InternalRequest(
        messages=[
            Message(role="system", content="stable"),
            Message(role="user", content="hi"),
        ],
        model="gpt-6.1-sol",
        sampling=SamplingParams(thinking={"type": "enabled"}),
    )
    executor = FrontierExecutor(
        api_key="sk-test",
        base_url="https://api.openai.com/v1",
        default_model="gpt-6.1-sol",
        provider="openai",
    )
    payload = executor._openai_responses_payload(request, stream=False)
    assert payload["input"][0]["role"] == "system"


def test_per_turn_instructions_stay_top_level_on_continuation():
    request = InternalRequest(
        messages=[
            Message(role="system", content="stable prefix"),
            Message(role="user", content="turn 1"),
            Message(role="assistant", content="ok"),
            Message(role="user", content="turn 2"),
        ],
        model="gpt-6.2-astra",
        sampling=SamplingParams(thinking={"type": "enabled"}),
        meta=RequestMeta(responses_instructions="summarize this turn only"),
    )
    executor = FrontierExecutor(
        api_key="sk-test",
        base_url="https://api.openai.com/v1",
        default_model="gpt-6.2-astra",
        provider="openai",
    )
    payload = executor._openai_responses_payload(request, stream=False)
    assert payload["instructions"] == "summarize this turn only"
    assert payload["input"][0] == {"role": "developer", "content": "stable prefix"}
    assert all(
        item.get("content") != "summarize this turn only"
        for item in payload["input"]
        if isinstance(item, dict)
    )

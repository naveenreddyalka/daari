"""OpenAI sampling parameters are honored, not silently dropped (issue #161).

`ChatCompletionRequest` declared six fields and set `extra="ignore"`, so a client
asking for bounded, deterministic, or JSON-shaped output got a 200 and none of it.
"""

from __future__ import annotations

import pytest

from daari.gateway.sampling import SamplingParams


class TestOllamaMapping:
    def test_max_tokens_becomes_num_predict(self):
        options = SamplingParams(max_tokens=64).ollama_options()
        assert options["num_predict"] == 64

    def test_top_p_seed_and_stop_pass_through(self):
        params = SamplingParams(top_p=0.1, seed=42, stop=["\n\n", "END"])
        options = params.ollama_options()
        assert options["top_p"] == 0.1
        assert options["seed"] == 42
        assert options["stop"] == ["\n\n", "END"]

    def test_unset_parameters_are_absent_rather_than_null(self):
        """Sending nulls would override Ollama's own defaults."""
        assert SamplingParams().ollama_options() == {}

    @pytest.mark.parametrize("value", [0.0, 2.0, -2.0, 0.3])
    def test_penalties_pass_through_under_their_own_names(self, value):
        """Ollama accepts both natively; no repeat_penalty is synthesized (#2817)."""
        params = SamplingParams(frequency_penalty=value, presence_penalty=value)
        assert params.ollama_options() == {
            "frequency_penalty": value,
            "presence_penalty": value,
        }

    def test_json_response_format_becomes_the_format_field_not_an_option(self):
        params = SamplingParams(response_format_json=True)
        assert params.ollama_format() == "json"
        assert "format" not in params.ollama_options()

    def test_no_format_when_json_was_not_requested(self):
        assert SamplingParams().ollama_format() is None


class TestOpenAIPassthrough:
    def test_supported_parameters_reach_a_frontier_payload(self):
        params = SamplingParams(
            max_tokens=100, top_p=0.5, seed=7, stop=["X"], presence_penalty=0.5
        )
        payload = params.openai_payload()
        assert payload == {
            "max_tokens": 100,
            "top_p": 0.5,
            "seed": 7,
            "stop": ["X"],
            "presence_penalty": 0.5,
        }

    def test_json_mode_is_expressed_in_openai_shape(self):
        payload = SamplingParams(response_format_json=True).openai_payload()
        assert payload["response_format"] == {"type": "json_object"}

    def test_nothing_is_sent_when_nothing_was_asked_for(self):
        assert SamplingParams().openai_payload() == {}

    def test_reasoning_effort_reaches_openai_payload(self):
        payload = SamplingParams(reasoning_effort="high").openai_payload()
        assert payload["reasoning_effort"] == "high"


class TestReasoningEffort:
    """OpenAI reasoning_effort → frontier passthrough + Ollama think (#297)."""

    def test_from_openai_body_keeps_effort(self):
        params = SamplingParams.from_openai_body({"reasoning_effort": "medium"})
        assert params.reasoning_effort == "medium"

    def test_invalid_effort_shapes_are_dropped(self):
        assert SamplingParams.from_openai_body({"reasoning_effort": 3}).reasoning_effort is None
        assert SamplingParams.from_openai_body({"reasoning_effort": ""}).reasoning_effort is None

    def test_ollama_think_mapping(self):
        # minimal → omit (lowest / no explicit think); low/medium/high map 1:1.
        assert SamplingParams(reasoning_effort="minimal").ollama_think() is None
        assert SamplingParams(reasoning_effort="low").ollama_think() == "low"
        assert SamplingParams(reasoning_effort="medium").ollama_think() == "medium"
        assert SamplingParams(reasoning_effort="high").ollama_think() == "high"

    def test_unknown_effort_string_is_omitted_from_think(self):
        assert SamplingParams(reasoning_effort="ultra").ollama_think() is None

    def test_effort_splits_the_cache(self):
        assert (
            SamplingParams(reasoning_effort="low").cache_fingerprint()
            != SamplingParams(reasoning_effort="high").cache_fingerprint()
        )

    def test_effort_does_not_warn_locally(self):
        # Models without thinking support ignore silently (AC3).
        assert SamplingParams(reasoning_effort="high").unsupported_locally() == []

    def test_model_supports_thinking_heuristic(self):
        from daari.gateway.sampling import model_supports_thinking

        assert model_supports_thinking("gpt-oss:20b")
        assert model_supports_thinking("qwen3:8b")
        assert model_supports_thinking("deepseek-r1:thinking")
        assert not model_supports_thinking("llama3.2:3b")


class TestWarnings:
    def test_presence_penalty_is_honored_on_ollama(self):
        params = SamplingParams(presence_penalty=0.7)
        assert params.unsupported_locally() == []
        assert params.dropped_param_names() == []

    def test_presence_penalty_still_reported_on_non_ollama_backends(self):
        params = SamplingParams(presence_penalty=0.7, n=3)
        warnings = params.unsupported_locally(ollama=False)
        assert "presence_penalty" in warnings[0]
        assert params.dropped_param_names(ollama=False) == ["presence_penalty", "n"]

    def test_multiple_choices_warn(self):
        assert any("n" == w.split()[0] for w in SamplingParams(n=3).unsupported_locally())

    def test_logprobs_warn(self):
        assert any("logprobs" in w for w in SamplingParams(logprobs=True).unsupported_locally())

    def test_required_tool_choice_warns(self):
        warnings = SamplingParams(tool_choice="required").unsupported_locally()
        assert any("tool_choice" in warning for warning in warnings)

    def test_honored_parameters_do_not_warn(self):
        params = SamplingParams(max_tokens=10, top_p=0.5, seed=1, stop=["a"])
        assert params.unsupported_locally() == []

    def test_n_of_one_is_not_a_warning(self):
        assert SamplingParams(n=1).unsupported_locally() == []


class TestCacheFingerprint:
    def test_different_seeds_do_not_share_a_fingerprint(self):
        assert (
            SamplingParams(seed=1).cache_fingerprint()
            != SamplingParams(seed=2).cache_fingerprint()
        )

    def test_different_max_tokens_do_not_share_a_fingerprint(self):
        assert (
            SamplingParams(max_tokens=10).cache_fingerprint()
            != SamplingParams(max_tokens=100).cache_fingerprint()
        )

    def test_equivalent_params_share_a_fingerprint(self):
        assert (
            SamplingParams(max_tokens=10, top_p=0.5).cache_fingerprint()
            == SamplingParams(top_p=0.5, max_tokens=10).cache_fingerprint()
        )

    def test_empty_params_fingerprint_is_stable_and_empty(self):
        """Requests that ask for nothing must keep hitting pre-#161 entries."""
        assert SamplingParams().cache_fingerprint() == ""

    def test_presence_penalty_splits_the_fingerprint(self):
        assert (
            SamplingParams(presence_penalty=0.5).cache_fingerprint()
            != SamplingParams(presence_penalty=1.0).cache_fingerprint()
        )

    def test_parameters_that_cannot_be_honored_stay_out_of_the_fingerprint(self):
        """A dropped parameter did not change the answer, so it must not split the cache."""
        assert SamplingParams(n=4).cache_fingerprint() == ""
        assert SamplingParams(logprobs=True).cache_fingerprint() == ""


class TestParsingFromClientBody:
    def test_response_format_object_is_recognized(self):
        params = SamplingParams.from_openai_body(
            {"response_format": {"type": "json_object"}}
        )
        assert params.response_format_json is True

    def test_other_response_formats_are_not_treated_as_json(self):
        params = SamplingParams.from_openai_body({"response_format": {"type": "text"}})
        assert params.response_format_json is False

    def test_json_schema_is_kept_and_requires_json(self):
        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
        params = SamplingParams.from_openai_body(
            {
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "result", "schema": schema},
                }
            }
        )
        assert params.response_format_json is True
        assert params.json_schema == schema
        assert params.ollama_format() == schema
        assert params.openai_payload()["response_format"]["type"] == "json_schema"

    def test_json_schema_name_and_strict_round_trip(self):
        """Client name + strict must reach openai_payload (not hardcoded daari) (#1008)."""
        schema = {"type": "object", "properties": {"x": {"type": "string"}}}
        params = SamplingParams.from_openai_body(
            {
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "my_schema",
                        "strict": True,
                        "schema": schema,
                    },
                }
            }
        )
        assert params.json_schema == schema
        assert params.json_schema_name == "my_schema"
        assert params.json_schema_strict is True
        # Ollama stays schema-only.
        assert params.ollama_format() == schema
        wrapper = params.openai_payload()["response_format"]["json_schema"]
        assert wrapper == {"name": "my_schema", "strict": True, "schema": schema}
        # Regression: must not rename to the old hardcoded "daari".
        assert wrapper["name"] != "daari"

    def test_json_schema_without_name_defaults_to_daari(self):
        schema = {"type": "object"}
        params = SamplingParams(json_schema=schema)
        assert params.openai_payload()["response_format"]["json_schema"]["name"] == "daari"
        assert "strict" not in params.openai_payload()["response_format"]["json_schema"]

    def test_malformed_json_schema_is_ignored(self, monkeypatch):
        events: list[str] = []
        monkeypatch.setattr(
            "daari.gateway.request_log.log_gateway_event",
            lambda event, payload: events.append(event),
        )
        params = SamplingParams.from_openai_body(
            {"response_format": {"type": "json_schema", "json_schema": "nope"}}
        )
        assert params.json_schema is None
        assert params.response_format_json is False
        assert "json_schema_ignored" in events

    def test_string_stop_is_normalized_to_a_list(self):
        assert SamplingParams.from_openai_body({"stop": "END"}).stop == ["END"]

    def test_tool_choice_string_is_kept(self):
        assert SamplingParams.from_openai_body({"tool_choice": "none"}).tool_choice == "none"

    def test_tool_choice_object_is_preserved(self):
        """`{"type": "function", ...}` is kept so L6 can force that function (#934)."""
        body = {"tool_choice": {"type": "function", "function": {"name": "f"}}}
        params = SamplingParams.from_openai_body(body)
        assert params.tool_choice == {"type": "function", "function": {"name": "f"}}
        assert params.openai_payload()["tool_choice"]["function"]["name"] == "f"

    def test_tool_choice_required_reaches_openai_payload(self):
        assert SamplingParams(tool_choice="required").openai_payload()["tool_choice"] == "required"

    def test_unknown_keys_are_ignored_without_error(self):
        assert SamplingParams.from_openai_body({"future_param": 1}) == SamplingParams()

    @pytest.mark.parametrize("value", [0, -5, None])
    def test_non_positive_max_tokens_is_dropped(self, value):
        assert SamplingParams.from_openai_body({"max_tokens": value}).max_tokens is None

    def test_max_completion_tokens_is_accepted_as_an_alias(self):
        """Newer OpenAI clients send max_completion_tokens instead."""
        params = SamplingParams.from_openai_body({"max_completion_tokens": 32})
        assert params.max_tokens == 32

    def test_max_tokens_wins_when_the_newer_key_is_present_but_null(self):
        """A parsed request body carries both keys, one of them None."""
        body = {"max_tokens": 24, "max_completion_tokens": None}
        assert SamplingParams.from_openai_body(body).max_tokens == 24

    def test_newer_key_takes_precedence_when_both_are_set(self):
        body = {"max_tokens": 24, "max_completion_tokens": 99}
        assert SamplingParams.from_openai_body(body).max_tokens == 99


class TestAnthropicBody:
    def test_service_tier_is_forwarded_on_openai_payload(self):
        params = SamplingParams.from_openai_body({"service_tier": "priority"})
        assert params.openai_payload()["service_tier"] == "priority"

    def test_anthropic_names_are_read(self):
        params = SamplingParams.from_anthropic_body(
            {"max_tokens": 100, "top_p": 0.5, "top_k": 10, "stop_sequences": ["END"]}
        )
        assert params.max_tokens == 100
        assert params.top_p == 0.5
        assert params.top_k == 10
        assert params.stop == ["END"]

    def test_output_format_json_schema_is_kept(self):
        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
        params = SamplingParams.from_anthropic_body(
            {
                "max_tokens": 50,
                "output_format": {"type": "json_schema", "schema": schema},
            }
        )
        assert params.json_schema == schema
        assert params.response_format_json is True
        assert params.ollama_format() == schema

    def test_output_format_json_schema_wrapper_is_kept(self):
        schema = {"type": "object", "properties": {"n": {"type": "integer"}}}
        params = SamplingParams.from_anthropic_body(
            {
                "output_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "result", "schema": schema},
                }
            }
        )
        assert params.json_schema == schema

    def test_malformed_output_format_is_ignored(self, monkeypatch):
        events: list[str] = []
        monkeypatch.setattr(
            "daari.gateway.request_log.log_gateway_event",
            lambda event, payload: events.append(event),
        )
        params = SamplingParams.from_anthropic_body(
            {"output_format": {"type": "json_schema", "schema": "nope"}}
        )
        assert params.json_schema is None
        assert params.response_format_json is False
        assert "json_schema_ignored" in events

    def test_top_k_maps_to_ollama_but_not_to_openai(self):
        """top_k is not in the chat-completions schema; strict providers 400 on it."""
        params = SamplingParams(top_k=7)
        assert params.ollama_options()["top_k"] == 7
        assert "top_k" not in params.openai_payload()

    def test_responses_cap_is_read_from_its_own_key(self):
        params = SamplingParams.from_responses_body(
            {"max_output_tokens": 15, "top_p": 0.9, "max_tokens": None}
        )
        assert params.max_tokens == 15
        assert params.top_p == 0.9

    def test_ollama_option_names_are_read(self):
        params = SamplingParams.from_ollama_options(
            {"num_predict": 30, "top_k": 4, "seed": 2, "stop": ["END"], "temperature": 0.1}
        )
        assert params.max_tokens == 30
        assert params.top_k == 4
        assert params.seed == 2
        assert params.stop == ["END"]

    def test_ollama_unlimited_sentinel_is_not_a_request(self):
        """-1 means 'no limit', which is the same as asking for nothing."""
        assert SamplingParams.from_ollama_options({"num_predict": -1}).max_tokens is None

    def test_top_k_splits_the_cache(self):
        assert SamplingParams(top_k=7).cache_fingerprint() != SamplingParams().cache_fingerprint()


class TestAgentSdkSamplingKnobs:
    """parallel_tool_calls / logit_bias / top_logprobs (#940)."""

    def test_from_openai_body_parses_all_three(self):
        params = SamplingParams.from_openai_body(
            {
                "parallel_tool_calls": False,
                "logit_bias": {"42": -100, "7": 5.5},
                "top_logprobs": 3,
            }
        )
        assert params.parallel_tool_calls is False
        assert params.logit_bias == {"42": -100.0, "7": 5.5}
        assert params.top_logprobs == 3

    def test_openai_payload_forwards_knobs(self):
        payload = SamplingParams(
            parallel_tool_calls=True,
            logit_bias={"1": 2.0},
            top_logprobs=5,
        ).openai_payload()
        assert payload["parallel_tool_calls"] is True
        assert payload["logit_bias"] == {"1": 2.0}
        assert payload["top_logprobs"] == 5

    def test_unsupported_locally_notes(self):
        notes = SamplingParams(
            parallel_tool_calls=False,
            logit_bias={"1": 1.0},
            top_logprobs=2,
        ).unsupported_locally()
        assert any("parallel_tool_calls" in note for note in notes)
        assert any("logit_bias" in note for note in notes)
        assert any("top_logprobs" in note for note in notes)

    def test_honored_fields_split_cache(self):
        base = SamplingParams().cache_fingerprint()
        assert SamplingParams(parallel_tool_calls=False).cache_fingerprint() != base
        assert SamplingParams(logit_bias={"9": -1.0}).cache_fingerprint() != base
        assert SamplingParams(top_logprobs=1).cache_fingerprint() != base

    def test_malformed_shapes_are_dropped(self):
        params = SamplingParams.from_openai_body(
            {
                "parallel_tool_calls": "yes",
                "logit_bias": "nope",
                "top_logprobs": True,
            }
        )
        assert params.parallel_tool_calls is None
        assert params.logit_bias is None
        assert params.top_logprobs is None


class TestOllamaFacadeLogprobs:
    """Facade top-level logprobs / top_logprobs map onto SamplingParams (#1031)."""

    def test_from_ollama_facade_maps_logprobs(self):
        params = SamplingParams.from_ollama_facade(
            None, logprobs=True, top_logprobs=3
        )
        assert params.logprobs is True
        assert params.top_logprobs == 3
        assert "logprobs" in params.dropped_param_names()
        assert "top_logprobs" in params.dropped_param_names()
        payload = params.openai_payload()
        assert payload["logprobs"] is True
        assert payload["top_logprobs"] == 3

    def test_from_ollama_facade_ignores_malformed_top_logprobs(self):
        params = SamplingParams.from_ollama_facade(None, top_logprobs=True)
        assert params.top_logprobs is None

    def test_from_ollama_facade_maps_034_knobs(self):
        params = SamplingParams.from_ollama_facade(
            None,
            tool_search=True,
            response_compaction={"enabled": True},
        )
        assert params.tool_search is True
        assert params.response_compaction == {"enabled": True}
        assert params.ollama_034_knob_names() == [
            "tool_search",
            "response_compaction",
        ]
        # Not unconditionally dropped — only when the hop is not Ollama (#1066).
        assert "tool_search" not in params.dropped_param_names()


class TestAnthropicSpeedCacheFingerprint:
    """L0 must not share an entry across Anthropic speed modes (#1798)."""

    _body = {
        "model": "claude-opus-5-5",
        "max_tokens": 32,
        "top_p": 0.5,
        "messages": [{"role": "user", "content": "ping"}],
    }

    def test_speed_values_produce_distinct_fingerprints(self):
        fast = SamplingParams.from_anthropic_body({**self._body, "speed": "fast"})
        standard = SamplingParams.from_anthropic_body({**self._body, "speed": "standard"})
        assert fast.honored_fields()["speed"] == "fast"
        assert standard.honored_fields()["speed"] == "standard"
        assert fast.cache_fingerprint() != standard.cache_fingerprint()

    def test_omitted_speed_keeps_the_unset_fingerprint(self):
        plain = SamplingParams.from_anthropic_body(self._body)
        baseline = SamplingParams(max_tokens=32, top_p=0.5)
        assert "speed" not in plain.honored_fields()
        assert plain.cache_fingerprint() == baseline.cache_fingerprint()
        assert plain.cache_fingerprint() != SamplingParams.from_anthropic_body(
            {**self._body, "speed": "fast"}
        ).cache_fingerprint()

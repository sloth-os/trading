"""Base URL normalization, presets, official-host detection and capability flag layering."""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.llm.capabilities import (
    MAX_MODELS_KEPT,
    Capabilities,
    capabilities_for,
    default_capabilities,
    flags_for,
    host_preset,
    pack_layers,
    remember,
    resolve_capabilities,
    structured_output_mode,
    unpack_layers,
    validate_flags,
    with_user_flags,
)
from app.llm.types import EndpointConfig, LLMErrorKind
from app.llm.urls import (
    PRESETS,
    BaseUrlError,
    effective_request_url,
    is_official_anthropic,
    is_official_openai,
    normalize_base_url,
    preset_for,
)


@pytest.mark.parametrize(
    ("protocol", "given", "expected"),
    [
        ("openai", "https://h.test", "https://h.test/v1"),
        ("openai", "  https://H.Test/v1/  ", "https://h.test/v1"),
        ("openai", "https://h.test/v1/chat/completions", "https://h.test/v1"),
        ("openai", "https://h.test/api/v3", "https://h.test/api/v3"),
        ("openai", "https://h.test/v1beta/openai/", "https://h.test/v1beta/openai"),
        ("openai", "https://h.test:8443/openai/v1/chat/completions/", "https://h.test:8443/openai/v1"),
        ("openai", "https://api.deepseek.com", "https://api.deepseek.com"),  # preset: used as written
        ("anthropic", "https://h.test", "https://h.test"),
        ("anthropic", "https://h.test/v1", "https://h.test"),
        ("anthropic", "https://h.test/v1/messages", "https://h.test"),
        ("anthropic", "https://h.test/anthropic/v1/messages/", "https://h.test/anthropic"),
        ("anthropic", "https://api.z.ai/api/anthropic", "https://api.z.ai/api/anthropic"),
        ("demo", "anything", ""),
    ],
)
def test_normalize_base_url_table(protocol: str, given: str, expected: str) -> None:
    assert normalize_base_url(protocol, given) == expected


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("", "empty"),
        ("ftp://h.test/v1", "scheme"),
        ("h.test/v1", "scheme"),
        ("http://h.test/v1", "insecure_http"),
        ("https://user:pw@h.test/v1", "userinfo"),
        ("https://h.test/v1?api-version=1", "query"),
        ("https://h.test/v1#frag", "fragment"),
        ("https://h.test/a b", "invalid"),
        ("https://" + "a" * 3000 + ".test", "too_long"),
    ],
)
def test_normalize_base_url_rejects_with_typed_errors(url: str, code: str) -> None:
    with pytest.raises(BaseUrlError) as caught:
        normalize_base_url("openai", url)
    assert caught.value.code == code
    assert caught.value.kind is LLMErrorKind.CONFIG


def test_http_needs_the_egress_policy_and_unknown_protocols_are_refused() -> None:
    def allow(host: str, port: int) -> bool:
        return (host, port) == ("localhost", 11434)

    assert normalize_base_url("openai", "http://localhost:11434/v1", allow_http=allow) == "http://localhost:11434/v1"
    assert normalize_base_url("anthropic", "http://localhost:11434/v1", allow_http=allow) == "http://localhost:11434"
    with pytest.raises(BaseUrlError) as caught:
        normalize_base_url("openai", "http://localhost:1234/v1", allow_http=allow)
    assert caught.value.code == "insecure_http"
    with pytest.raises(BaseUrlError) as caught:
        normalize_base_url("responses", "https://h.test")
    assert caught.value.code == "protocol"


def test_effective_url_presets_and_official_hosts() -> None:
    assert effective_request_url("openai", "https://h.test/api/v3") == "https://h.test/api/v3/chat/completions"
    assert effective_request_url("anthropic", "https://h.test/anthropic") == "https://h.test/anthropic/v1/messages"
    assert effective_request_url("demo", "") == ""
    by_id = {preset.id: preset for preset in PRESETS}
    assert by_id["openai"].base_url("openai") == "https://api.openai.com/v1"
    assert by_id["anthropic"].base_url("anthropic") == "https://api.anthropic.com"
    for preset in PRESETS:  # every non-template preset survives normalization unchanged
        for protocol in ("openai", "anthropic"):
            url = preset.base_url(protocol)
            if url and not preset.template:
                assert normalize_base_url(protocol, url, allow_http=lambda host, port: True) == url
    found = preset_for("openai", "https://openrouter.ai/api/v1")
    assert found is not None and found.id == "openrouter"
    assert preset_for("openai", "https://unknown.example.test/v1") is None
    assert is_official_anthropic("https://api.anthropic.com")
    assert not is_official_anthropic("https://api.anthropic.com.evil.test")
    assert not is_official_anthropic("http://api.anthropic.com")
    assert not is_official_anthropic("https://api.anthropic.com:8443")
    assert is_official_openai("https://api.openai.com/v1") and not is_official_openai("https://openai.example.test/v1")


def test_capability_defaults_and_host_presets() -> None:
    unknown = default_capabilities("openai")
    assert unknown.stream_usage == "stream_options" and unknown.max_tokens_param == "max_tokens"
    assert unknown.tool_choice_modes == frozenset({"auto"}) and not unknown.strict_tools
    claude_compatible = default_capabilities("anthropic")
    assert claude_compatible.auth_style == "both" and not claude_compatible.json_schema
    assert not claude_compatible.sampling_params and not claude_compatible.betas_allowed
    assert not claude_compatible.server_fallbacks and claude_compatible.thinking == "default"

    official = resolve_capabilities("anthropic", "https://api.anthropic.com", "claude-opus-5-5")
    assert official.betas_allowed and official.server_fallbacks and official.auth_style == "bearer"
    assert official.json_schema and official.reasoning_control == "output_config"
    assert "required" not in official.tool_choice_modes
    assert not resolve_capabilities("anthropic", "https://api.anthropic.com", "claude-haiku-5-5").server_fallbacks
    assert host_preset("openai", "https://api.openai.com/v1")["max_tokens_param"] == "max_completion_tokens"
    assert host_preset("openai", "https://res.openai.azure.com/openai/v1")["auth_style"] == "api-key"
    assert host_preset("openai", "https://unknown.example.test/v1") == {}
    assert structured_output_mode("openai", unknown) == "json_schema"
    assert structured_output_mode("openai", unknown.replace(json_schema=False)) == "json_object"
    assert structured_output_mode("openai", unknown.replace(json_schema=False, json_object=False)) == "prompt"
    assert structured_output_mode("anthropic", claude_compatible) == "prompt"
    assert structured_output_mode("anthropic", official) == "json_schema"


def test_what_is_found_out_is_kept_for_the_model_it_was_found_out_with() -> None:
    user = {"stream_usage": "none"}
    kept = remember(with_user_flags(None, user), "a", learned={"strict_tools": False, "tools": False, "bogus": 1})
    assert flags_for(kept, "a") == {"learned": {"strict_tools": False}, "user": user}  # the next call asks for tools
    assert flags_for(kept, "b") == {"user": user}

    kept = remember(kept, "a", probed={"tools": False, "tool_choice_modes": ["auto", "required"]})
    kept = remember(kept, "b", learned={"json_schema": False})
    assert flags_for(kept, "a")["probed"] == {"tools": False, "tool_choice_modes": ["auto", "required"]}
    assert flags_for(kept, "b") == {"learned": {"json_schema": False}, "user": user}
    # A check counts more than what was learned before it, and replaces the last one.
    kept = remember(kept, "a", probed={"strict_tools": True, "tools": True})
    assert flags_for(kept, "a") == {"probed": {"strict_tools": True, "tools": True}, "user": user}
    kept = remember(kept, "a", learned={"strict_tools": False})
    assert flags_for(kept, "a")["learned"] == {"strict_tools": False}

    assert flags_for(with_user_flags(kept, {}), "b") == {"learned": {"json_schema": False}}
    assert json.loads(json.dumps(kept)) == kept
    # Before they were kept by model, nobody knows for which one they were found out.
    assert flags_for({"probed": {"tools": False}, "learned": {"tools": False}, "user": user}, "a") == {"user": user}


def test_of_a_limited_number_of_models_the_flags_are_kept() -> None:
    kept: dict[str, Any] = {}
    for number in range(3 * MAX_MODELS_KEPT):
        kept = remember(kept, f"m{number}", learned={"streaming": False})
        kept = remember(kept, "mine", learned={"streaming": False})
    assert len(kept["models"]) == MAX_MODELS_KEPT
    assert flags_for(kept, "mine") and flags_for(kept, f"m{number}") and not flags_for(kept, "m0")


def test_capability_layers_merge_in_order_and_round_trip() -> None:
    stored = pack_layers(
        probed={"json_schema": False, "stream_usage": "implicit"},
        learned={"json_schema": True, "tool_choice_modes": ["auto", "required"]},
        user={"stream_usage": "none", "context_window": 128000},
    )
    assert stored["learned"]["tool_choice_modes"] == ["auto", "required"]  # JSON-serializable
    resolved = resolve_capabilities("openai", "https://api.deepseek.com", "deepseek-chat", stored)
    assert resolved.reasoning_output == "reasoning_content"  # preset
    assert resolved.json_schema is True  # learned beats probed and preset
    assert resolved.stream_usage == "none"  # user beats probed
    assert resolved.tool_choice_modes == frozenset({"auto", "required"}) and resolved.context_window == 128000
    assert Capabilities.from_dict(resolved.to_dict()) == resolved

    # A flat dict is the user layer; unknown flags and bad values are ignored when reading.
    flat = unpack_layers({"sampling_params": False, "stream_usage": "sometimes", "nonsense": True})
    assert flat == {"probed": {}, "learned": {}, "user": {"sampling_params": False}}
    endpoint = EndpointConfig("openai", "https://h.test/v1", "k", "m", capabilities={"sampling_params": False})
    assert capabilities_for(endpoint).sampling_params is False
    with pytest.raises(ValueError, match="stream_usage"):
        validate_flags({"stream_usage": "sometimes"})
    with pytest.raises(ValueError, match="unknown capability flag"):
        validate_flags({"nonsense": True})

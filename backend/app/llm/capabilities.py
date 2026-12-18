"""Capability flags per endpoint and model.

"Compatible" endpoints differ in nearly every optional parameter, so the adapters send only what a flag
allows. Flags come from four sources, merged in this order (later wins)::

    preset  <  probed  <  learned  <  user

* ``preset``  — defaults per protocol plus what is known about well-known hosts (computed here);
* ``probed``  — results of the optional capability probe;
* ``learned`` — flags a client learned from provider errors (:meth:`LLMClient.learned_capabilities`);
* ``user``    — explicit overrides.

``EndpointConfig.capabilities`` stores the three non-preset layers as
``{"probed": {...}, "learned": {...}, "user": {...}}`` (:func:`pack_layers`); a flat ``{flag: value}`` dict
is accepted as well and treated as the ``user`` layer. Unknown flags and invalid values are ignored when
reading, so stored data from another version can never break a request.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from app.llm.types import PROTOCOL_ANTHROPIC, PROTOCOL_OPENAI, EndpointConfig
from app.llm.urls import host_of, is_official_anthropic

__all__ = [
    "PROVENANCES",
    "STORED_LAYERS",
    "TOOL_CHOICE_MODES",
    "Capabilities",
    "capabilities_for",
    "clean_flags",
    "default_capabilities",
    "host_preset",
    "merge_learned",
    "pack_layers",
    "resolve_capabilities",
    "structured_output_mode",
    "supports_server_fallbacks",
    "unpack_layers",
    "validate_flags",
]

PROVENANCES = ("preset", "probed", "learned", "user")
STORED_LAYERS = PROVENANCES[1:]
TOOL_CHOICE_MODES = frozenset({"auto", "none", "required", "named"})

_STREAM_USAGE = frozenset({"stream_options", "implicit", "none"})
_MAX_TOKENS_PARAMS = frozenset({"max_tokens", "max_completion_tokens"})
_SYSTEM_ROLES = frozenset({"system", "developer"})
_REASONING_CONTROLS = frozenset({"none", "reasoning_effort", "output_config"})
_REASONING_OUTPUTS = frozenset({"auto", "none", "reasoning_content", "reasoning", "think_tags", "thinking_blocks"})
_REASONING_REPLAYS = frozenset({"none", "required_with_tools", "verbatim"})
_THINKING_MODES = frozenset({"default", "adaptive", "disabled"})
_AUTH_STYLES = frozenset({"bearer", "x-api-key", "both", "api-key"})


@dataclass(frozen=True, slots=True)
class Capabilities:
    """Effective capability flags of one endpoint and model.

    The class defaults describe an unknown OpenAI-compatible endpoint; use
    :func:`default_capabilities` for the per-protocol defaults.
    """

    #: ``stream: true`` is usable. False = the endpoint answers streamed requests with a non-SSE body.
    streaming: bool = True
    #: How usage is obtained while streaming: ``stream_options`` (ask for it), ``implicit`` (sent
    #: unasked), ``none`` (never sent; usage is estimated).
    stream_usage: str = "stream_options"
    #: Name of the output-limit parameter on the OpenAI protocol.
    max_tokens_param: str = "max_tokens"
    #: Role of the system message on the OpenAI protocol.
    system_role: str = "system"
    #: Tool definitions are accepted.
    tools: bool = True
    #: ``tool_choice`` values that may be sent; ``auto`` is expressed by omitting the parameter.
    tool_choice_modes: frozenset[str] = frozenset({"auto"})
    #: ``parallel_tool_calls`` (OpenAI) / ``disable_parallel_tool_use`` (Anthropic) may be sent.
    parallel_tool_calls_param: bool = False
    #: Tools may carry ``strict: true`` with the strict form of their schema.
    strict_tools: bool = False
    #: Native structured output: ``response_format`` json_schema / ``output_config.format``.
    json_schema: bool = True
    #: The json_schema response format may carry ``strict: true`` (OpenAI protocol).
    json_schema_strict: bool = True
    #: ``response_format: {"type": "json_object"}`` is accepted (OpenAI protocol).
    json_object: bool = True
    #: ``temperature`` is accepted (sent only when a value was set).
    sampling_params: bool = True
    #: ``stop`` / ``stop_sequences`` is accepted (sent only when the request has stop sequences).
    stop_param: bool = True
    #: How reasoning effort is requested: ``none``, ``reasoning_effort`` (OpenAI protocol) or
    #: ``output_config`` (Anthropic protocol, ``output_config.effort``).
    reasoning_control: str = "none"
    #: Where reasoning appears. ``auto`` detects reasoning fields and leading think tags; ``none``,
    #: ``reasoning_content``, ``reasoning`` and ``thinking_blocks`` leave ``content`` untouched.
    reasoning_output: str = "auto"
    #: Replay of provider-native reasoning to the endpoint that produced it: ``verbatim``,
    #: ``required_with_tools`` (only on turns with tool calls) or ``none`` (stripped).
    reasoning_replay: str = "verbatim"
    #: The ``thinking`` request parameter on the Anthropic protocol: ``default`` omits it.
    thinking: str = "default"
    #: Known limits of the model; ``None`` = unknown.
    context_window: int | None = None
    max_output_tokens: int | None = None
    #: Which headers carry the key. Anthropic protocol: ``bearer``, ``x-api-key`` or ``both``;
    #: OpenAI protocol: ``bearer`` or ``api-key`` (bearer plus an ``api-key`` header, Azure).
    auth_style: str = "bearer"
    #: Override of the ``anthropic-version`` header; empty = the SDK default.
    anthropic_version: str = ""
    #: ``anthropic-beta`` headers may be sent. Honoured only for the official Anthropic host.
    betas_allowed: bool = False
    #: Server-side refusal fallbacks are requested. Honoured only for the official Anthropic host.
    server_fallbacks: bool = False

    def replace(self, **changes: Any) -> Capabilities:
        return dataclasses.replace(self, **changes)

    def to_dict(self) -> dict[str, Any]:
        """JSON-serializable flags (sets become sorted lists)."""
        out: dict[str, Any] = {}
        for item in dataclasses.fields(self):
            value = getattr(self, item.name)
            out[item.name] = sorted(value) if isinstance(value, frozenset) else value
        return out

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any], *, base: Capabilities | None = None) -> Capabilities:
        """``base`` (default: the class defaults) with every valid flag of ``raw`` applied."""
        return dataclasses.replace(base or cls(), **clean_flags(raw))


def _boolean(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    raise ValueError("expected true or false")


def _choice(allowed: frozenset[str]) -> Callable[[Any], str]:
    def convert(value: Any) -> str:
        if isinstance(value, str) and value in allowed:
            return value
        raise ValueError(f"expected one of: {', '.join(sorted(allowed))}")

    return convert


def _modes(value: Any) -> frozenset[str]:
    if isinstance(value, (list, tuple, set, frozenset)) and all(isinstance(v, str) for v in value):
        modes = frozenset(value)
        if modes <= TOOL_CHOICE_MODES:
            return modes | {"auto"}
    raise ValueError(f"expected a list drawn from: {', '.join(sorted(TOOL_CHOICE_MODES))}")


def _optional_positive_int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    raise ValueError("expected a positive integer or null")


def _version(value: Any) -> str:
    if isinstance(value, str) and len(value) <= 32 and all(c.isalnum() or c in "-._" for c in value):
        return value
    raise ValueError("expected a version string such as 2023-06-01")


_CONVERTERS: dict[str, Callable[[Any], Any]] = {
    "streaming": _boolean,
    "stream_usage": _choice(_STREAM_USAGE),
    "max_tokens_param": _choice(_MAX_TOKENS_PARAMS),
    "system_role": _choice(_SYSTEM_ROLES),
    "tools": _boolean,
    "tool_choice_modes": _modes,
    "parallel_tool_calls_param": _boolean,
    "strict_tools": _boolean,
    "json_schema": _boolean,
    "json_schema_strict": _boolean,
    "json_object": _boolean,
    "sampling_params": _boolean,
    "stop_param": _boolean,
    "reasoning_control": _choice(_REASONING_CONTROLS),
    "reasoning_output": _choice(_REASONING_OUTPUTS),
    "reasoning_replay": _choice(_REASONING_REPLAYS),
    "thinking": _choice(_THINKING_MODES),
    "context_window": _optional_positive_int,
    "max_output_tokens": _optional_positive_int,
    "auth_style": _choice(_AUTH_STYLES),
    "anthropic_version": _version,
    "betas_allowed": _boolean,
    "server_fallbacks": _boolean,
}


def validate_flags(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Strictly validate user-supplied flags. Raises ``ValueError`` naming the first bad flag."""
    out: dict[str, Any] = {}
    for name, value in raw.items():
        converter = _CONVERTERS.get(name)
        if converter is None:
            raise ValueError(f"unknown capability flag {name!r}")
        try:
            out[name] = converter(value)
        except ValueError as exc:
            raise ValueError(f"capability flag {name!r}: {exc}") from exc
    return out


def clean_flags(raw: Mapping[str, Any]) -> dict[str, Any]:
    """The valid flags of ``raw``; unknown names and invalid values are dropped."""
    out: dict[str, Any] = {}
    for name, value in raw.items():
        converter = _CONVERTERS.get(name) if isinstance(name, str) else None
        if converter is None:
            continue
        try:
            out[name] = converter(value)
        except ValueError:
            continue
    return out


def _serializable(flags: Mapping[str, Any]) -> dict[str, Any]:
    return {name: sorted(value) if isinstance(value, frozenset) else value for name, value in flags.items()}


_ANTHROPIC_DEFAULTS = Capabilities(
    stream_usage="implicit",
    json_schema=False,
    json_schema_strict=False,
    json_object=False,
    sampling_params=False,
    reasoning_output="thinking_blocks",
    auth_style="both",
)


def default_capabilities(protocol: str) -> Capabilities:
    """Defaults for an endpoint about which nothing is known."""
    return _ANTHROPIC_DEFAULTS if protocol == PROTOCOL_ANTHROPIC else Capabilities()


_ALL_CHOICES = frozenset({"auto", "none", "required", "named"})
_COMMON_CHOICES = frozenset({"auto", "none", "required"})

_OPENAI_OFFICIAL: dict[str, Any] = {
    "max_tokens_param": "max_completion_tokens",
    "tool_choice_modes": _ALL_CHOICES,
    "parallel_tool_calls_param": True,
    "strict_tools": True,
    "reasoning_control": "reasoning_effort",
    "reasoning_output": "none",
}

#: What is documented about well-known OpenAI-compatible hosts (exact host names).
_OPENAI_HOST_PRESETS: dict[str, dict[str, Any]] = {
    "api.openai.com": _OPENAI_OFFICIAL,
    "generativelanguage.googleapis.com": {
        "tool_choice_modes": _COMMON_CHOICES,
        "reasoning_control": "reasoning_effort",
    },
    "openrouter.ai": {"stream_usage": "implicit", "reasoning_output": "reasoning"},
    "api.deepseek.com": {
        "json_schema": False,
        "reasoning_control": "reasoning_effort",
        "reasoning_output": "reasoning_content",
    },
    "api.x.ai": {"reasoning_control": "reasoning_effort"},
    "api.fireworks.ai": {"stream_usage": "implicit"},
    "api.mistral.ai": {"parallel_tool_calls_param": True},
    "api.moonshot.ai": {
        "max_tokens_param": "max_completion_tokens",
        "tool_choice_modes": _ALL_CHOICES,
        "reasoning_control": "reasoning_effort",
        "reasoning_output": "reasoning_content",
    },
    "api.z.ai": {"json_schema": False, "reasoning_control": "reasoning_effort"},
    "api.minimax.io": {"sampling_params": False},
    "dashscope-intl.aliyuncs.com": {"reasoning_output": "reasoning_content"},
    "api.siliconflow.com": {"reasoning_output": "reasoning_content"},
}
_AZURE_OPENAI_SUFFIX = ".openai.azure.com"

#: Claude-compatible third-party hosts.
_ANTHROPIC_HOST_PRESETS: dict[str, dict[str, Any]] = {
    "api.deepseek.com": {"tool_choice_modes": frozenset({"auto", "none"}), "reasoning_control": "output_config"},
    "openrouter.ai": {"reasoning_control": "output_config", "sampling_params": True},
    "dashscope-intl.aliyuncs.com": {"tool_choice_modes": frozenset({"auto", "none"})},
}

_ANTHROPIC_OFFICIAL: dict[str, Any] = {
    "tool_choice_modes": frozenset({"auto", "none"}),
    "parallel_tool_calls_param": True,
    "strict_tools": True,
    "json_schema": True,
    "reasoning_control": "output_config",
    "auth_style": "bearer",
    "betas_allowed": True,
    "server_fallbacks": True,
}


def supports_server_fallbacks(model: str) -> bool:
    """Claude Haiku has no server-side refusal fallback (``"default"`` would leave the refusal in place)."""
    return "haiku" not in model.lower()


def host_preset(protocol: str, base_url: str, model: str = "") -> dict[str, Any]:
    """Flags known for the host of ``base_url`` (the ``preset`` layer on top of the protocol defaults)."""
    host = host_of(base_url)
    if protocol == PROTOCOL_OPENAI:
        if host.endswith(_AZURE_OPENAI_SUFFIX):
            return {**_OPENAI_OFFICIAL, "auth_style": "api-key"}
        return dict(_OPENAI_HOST_PRESETS.get(host, {}))
    if protocol == PROTOCOL_ANTHROPIC:
        if is_official_anthropic(base_url):
            preset = dict(_ANTHROPIC_OFFICIAL)
            preset["server_fallbacks"] = supports_server_fallbacks(model)
            return preset
        return dict(_ANTHROPIC_HOST_PRESETS.get(host, {}))
    return {}


def unpack_layers(stored: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Split a stored capability dict into its ``probed`` / ``learned`` / ``user`` layers (cleaned)."""
    layers: dict[str, dict[str, Any]] = {name: {} for name in STORED_LAYERS}
    if not stored:
        return layers
    if any(name in stored and isinstance(stored[name], Mapping) for name in STORED_LAYERS):
        for name in STORED_LAYERS:
            layer = stored.get(name)
            if isinstance(layer, Mapping):
                layers[name] = clean_flags(layer)
    else:
        layers["user"] = clean_flags(stored)
    return layers


def pack_layers(
    *,
    probed: Mapping[str, Any] | None = None,
    learned: Mapping[str, Any] | None = None,
    user: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The JSON-serializable dict to store in ``EndpointConfig.capabilities`` (empty layers omitted)."""
    out: dict[str, Any] = {}
    for name, layer in (("probed", probed), ("learned", learned), ("user", user)):
        cleaned = clean_flags(layer or {})
        if cleaned:
            out[name] = _serializable(cleaned)
    return out


def merge_learned(stored: Mapping[str, Any] | None, learned: Mapping[str, Any]) -> dict[str, Any]:
    """``stored`` with newly learned flags merged into its ``learned`` layer (for persisting)."""
    layers = unpack_layers(stored)
    layers["learned"] = {**layers["learned"], **clean_flags(learned)}
    return pack_layers(**layers)


def resolve_capabilities(
    protocol: str, base_url: str, model: str = "", stored: Mapping[str, Any] | None = None
) -> Capabilities:
    """Effective flags: protocol defaults, then host preset, probed, learned and user layers."""
    layers = unpack_layers(stored)
    merged: dict[str, Any] = clean_flags(host_preset(protocol, base_url, model))
    for name in STORED_LAYERS:
        merged.update(layers[name])
    return dataclasses.replace(default_capabilities(protocol), **merged)


def capabilities_for(endpoint: EndpointConfig) -> Capabilities:
    """Effective flags of an endpoint configuration."""
    return resolve_capabilities(endpoint.protocol, endpoint.base_url, endpoint.model, endpoint.capabilities)


def structured_output_mode(protocol: str, capabilities: Capabilities) -> str:
    """How the wire client expresses ``LLMRequest.response_schema`` for an endpoint with these flags.

    ``json_schema``: the schema is enforced natively (``response_format`` / ``output_config.format``);
    ``json_object``: JSON mode without a schema (OpenAI protocol; the prompt must ask for JSON);
    ``prompt``: nothing is sent, the caller's prompt carries the whole instruction.
    """
    if capabilities.json_schema:
        return "json_schema"
    if protocol == PROTOCOL_OPENAI and capabilities.json_object:
        return "json_object"
    return "prompt"

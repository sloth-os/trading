"""Claude-compatible Anthropic Messages client (``POST {base}/v1/messages``).

The official ``anthropic`` SDK is used strictly as a wire client: no SDK retries, explicit timeouts, key
and base URL, the shared guarded HTTP client, raw stream iteration through
:class:`~app.llm.accumulators.AnthropicStreamAccumulator`.

Request rules (``docs/research/04-llm-api-compatibility.md`` §6.3, §8.2):

* body keys for an unknown host: ``model``, ``max_tokens``, ``messages``, ``system``, ``stream`` and plain
  tool definitions; no sampling parameters, no assistant prefill, no forced ``tool_choice``, ``thinking``
  left to the endpoint's default; ``output_config`` (effort, structured output), tool ``strict``,
  ``stop_sequences`` and ``tool_choice`` only where a capability flag allows them;
* all tool results of one step travel in ONE user message;
* third-party hosts receive the key as ``Authorization: Bearer`` and ``x-api-key`` and never an
  ``anthropic-beta`` header or Anthropic-only body key;
* the official host additionally gets server-side refusal fallbacks (``fallbacks: "default"`` with its
  beta header) unless the ``server_fallbacks`` flag is off. A refusal is a normal stop reason.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Coroutine
from typing import Any

import httpx2
from anthropic import AsyncAnthropic, Omit

from app.llm.accumulators import AnthropicStreamAccumulator
from app.llm.capabilities import Capabilities
from app.llm.errors import ProviderError
from app.llm.schema import SchemaNotStrictable, to_anthropic_strict
from app.llm.types import PROTOCOL_ANTHROPIC, LLMRequest, Message, TextPart, ToolResultPart
from app.llm.urls import is_official_anthropic
from app.llm.wire import (
    EMPTY_CONTENT,
    RequestPlan,
    SafeIds,
    TurnRecord,
    WireClient,
    repair_history,
    tool_choice_instruction,
)

__all__ = ["FALLBACK_BETA", "LEGACY_API_VERSION", "AnthropicMessagesClient", "sanitize_fallback_turn"]

#: Beta header that enables ``fallbacks: "default"`` on the official API.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
#: The version every Claude-compatible server understands; used when the SDK default is rejected.
LEGACY_API_VERSION = "2023-06-01"

_OPENING_USER_TURN = "(continue)"
_THINKING_BLOCKS = ("thinking", "redacted_thinking")
_MODEL_PAGE_SIZE = 1000

#: Flags to learn when the endpoint rejects a parameter that maps to exactly one set of flags.
_DEGRADE_FLAGS: dict[str, dict[str, Any]] = {
    "tool_choice": {"tool_choice_modes": frozenset({"auto"}), "parallel_tool_calls_param": False},
    "disable_parallel_tool_use": {"parallel_tool_calls_param": False},
    "strict": {"strict_tools": False},
    "stop_sequences": {"stop_param": False},
    "temperature": {"sampling_params": False},
    "fallbacks": {"server_fallbacks": False},
    "anthropic-beta": {"server_fallbacks": False},
}


def sanitize_fallback_turn(content: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply the echo rule for a turn served through a server-side fallback.

    Before the final ``fallback`` block, thinking, redacted thinking, connector text, client tool calls
    and unpaired server tool calls are dropped; text, every ``fallback`` block, paired server tool calls
    with their results and everything after the final ``fallback`` block are kept. Turns without a
    ``fallback`` block are returned unchanged.
    """
    last = max((index for index, block in enumerate(content) if block.get("type") == "fallback"), default=None)
    if last is None:
        return content
    paired = {block.get("tool_use_id") for block in content if str(block.get("type", "")).endswith("_tool_result")}
    kept: list[dict[str, Any]] = []
    for index, block in enumerate(content):
        kind = str(block.get("type", ""))
        if (
            index >= last
            or kind in ("fallback", "text")
            or (kind == "server_tool_use" and block.get("id") in paired)
            or (kind.endswith("_tool_result") and kind != "tool_result")
        ):
            kept.append(block)
    return kept


class AnthropicMessagesClient(WireClient[AnthropicStreamAccumulator]):
    """:class:`~app.llm.types.LLMClient` for Claude-compatible endpoints."""

    protocol = PROTOCOL_ANTHROPIC

    def _sdk(self, auth_style: str, api_version: str) -> AsyncAnthropic:
        key = self._api_key()
        headers: dict[str, Any] = {}
        if auth_style in ("both", "x-api-key"):
            headers["X-Api-Key"] = key
        if auth_style == "x-api-key":
            headers["Authorization"] = Omit()
        if api_version:
            headers["anthropic-version"] = api_version
        return AsyncAnthropic(
            api_key=key,
            base_url=self.endpoint.base_url,
            max_retries=0,
            timeout=self._timeout,
            default_headers=headers or None,
            http_client=self._http,
        )

    # ------------------------------------------------------------------ rendering

    def _assistant_blocks(self, message: Message, capabilities: Capabilities, ids: SafeIds) -> list[dict[str, Any]]:
        native = message.native
        if native is not None and self._is_replayable(message) and isinstance(native.payload, list):
            blocks = [copy.deepcopy(block) for block in native.payload if isinstance(block, dict) and block]
            blocks = sanitize_fallback_turn(blocks)
            if capabilities.reasoning_replay == "none":
                blocks = [block for block in blocks if block.get("type") not in _THINKING_BLOCKS]
            for block in blocks:
                if block.get("type") == "tool_use":
                    ids.native(str(block.get("id") or ""))
            return blocks
        rebuilt: list[dict[str, Any]] = []
        if message.text:
            rebuilt.append({"type": "text", "text": message.text})
        rebuilt.extend(
            {"type": "tool_use", "id": ids.rebuilt(call.id), "name": call.name, "input": call.args}
            for call in message.tool_calls
        )
        return rebuilt

    def render_messages(self, request: LLMRequest, capabilities: Capabilities) -> list[dict[str, Any]]:
        """The ``messages`` array: alternating turns starting with the user; the tool results of one step
        share one user message (results first, any text after)."""
        ids = SafeIds()
        rendered: list[dict[str, Any]] = []

        def extend(role: str, blocks: list[dict[str, Any]]) -> None:
            if not blocks:
                return
            if rendered and rendered[-1]["role"] == role:
                rendered[-1]["content"].extend(blocks)
            else:
                rendered.append({"role": role, "content": blocks})

        for message in repair_history(request.messages):
            if message.role == "user":
                extend("user", [{"type": "text", "text": message.text or EMPTY_CONTENT}])
            elif message.role == "assistant":
                extend("assistant", self._assistant_blocks(message, capabilities, ids))
            else:
                blocks: list[dict[str, Any]] = []
                for part in message.parts:
                    if isinstance(part, ToolResultPart) and ids.known(part.tool_call_id):
                        block: dict[str, Any] = {
                            "type": "tool_result",
                            "tool_use_id": ids.result(part.tool_call_id),
                            "content": part.content or EMPTY_CONTENT,
                        }
                        if part.is_error:
                            block["is_error"] = True
                        blocks.append(block)
                blocks.extend(
                    {"type": "text", "text": part.text}
                    for part in message.parts
                    if isinstance(part, TextPart) and part.text
                )
                extend("user", blocks)
        if not rendered or rendered[0]["role"] != "user":
            rendered.insert(0, {"role": "user", "content": [{"type": "text", "text": _OPENING_USER_TURN}]})
        for turn in rendered:
            content = turn["content"]
            if turn["role"] == "user" and len(content) == 1 and content[0].get("type") == "text":
                turn["content"] = content[0]["text"]
        return rendered

    def _tools(self, request: LLMRequest, strict: bool) -> tuple[list[dict[str, Any]], bool]:
        tools: list[dict[str, Any]] = []
        any_strict = False
        for spec in request.tools:
            tool: dict[str, Any] = {
                "name": spec.name,
                "description": spec.description,
                "input_schema": spec.input_schema,
            }
            if strict:
                try:
                    tool["input_schema"] = to_anthropic_strict(spec.input_schema)
                except SchemaNotStrictable:
                    pass
                else:
                    tool["strict"] = True
                    any_strict = True
            tools.append(tool)
        return tools, any_strict

    def _tool_choice(self, request: LLMRequest, capabilities: Capabilities, messages: list[dict[str, Any]]) -> Any:
        """The ``tool_choice`` value, or ``None`` to omit it. A tool call is forced only on endpoints a
        flag declares able to (never by default); otherwise the wish becomes an instruction."""
        modes = capabilities.tool_choice_modes
        serial = not request.parallel_tool_calls and capabilities.parallel_tool_calls_param
        if request.tool_choice == "none":
            if "none" in modes:
                return {"type": "none"}
            _append_instruction(messages, tool_choice_instruction("none"))
            return None
        choice: dict[str, Any] | None = None
        if request.tool_choice == "required":
            if "required" in modes:
                choice = {"type": "any"}
            else:
                _append_instruction(messages, tool_choice_instruction("required"))
        if serial:
            choice = {**(choice or {"type": "auto"}), "disable_parallel_tool_use": True}
        return choice

    def _plan(self, request: LLMRequest, capabilities: Capabilities, *, stream: bool) -> RequestPlan:
        if request.tools and not capabilities.tools:
            raise self._tools_unsupported()
        messages = self.render_messages(request, capabilities)
        kwargs: dict[str, Any] = {
            "model": self.endpoint.model,
            "max_tokens": self._output_limit(request, capabilities),
            "messages": messages,
        }
        sent: set[str] = set()
        options: dict[str, Any] = {
            "auth_style": capabilities.auth_style,
            "api_version": capabilities.anthropic_version,
        }
        if capabilities.anthropic_version != LEGACY_API_VERSION:
            sent.add("anthropic-version")
        if request.system:
            kwargs["system"] = request.system
        replayed = {
            block.get("type")
            for turn in messages
            if turn["role"] == "assistant"
            for block in turn["content"]
            if block.get("type") in _THINKING_BLOCKS
        }
        if replayed:
            options["replayed_thinking"] = True
            sent.update(("thinking", "signature", "redacted_thinking"))
        if request.tools:
            kwargs["tools"], strict = self._tools(request, capabilities.strict_tools)
            sent.add("tools")
            if strict:
                sent.add("strict")
            tool_choice = self._tool_choice(request, capabilities, messages)
            if tool_choice is not None:
                kwargs["tool_choice"] = tool_choice
                sent.update(("tool_choice", "disable_parallel_tool_use"))
        if capabilities.thinking != "default":
            kwargs["thinking"] = {"type": capabilities.thinking}
            sent.add("thinking")
        output_config = self._output_config(request, capabilities, options)
        if output_config:
            kwargs["output_config"] = output_config
            sent.add("output_config")
        if request.stop and capabilities.stop_param:
            kwargs["stop_sequences"] = list(request.stop)
            sent.add("stop_sequences")
        temperature = self._temperature(request)
        if temperature is not None and capabilities.sampling_params:
            kwargs["extra_body"] = {"temperature": temperature}
            sent.add("temperature")
        if (
            is_official_anthropic(self.endpoint.base_url)
            and capabilities.betas_allowed
            and capabilities.server_fallbacks
        ):
            options["fallbacks"] = True
            sent.update(("fallbacks", "anthropic-beta"))
        prompt_chars = len(json.dumps(kwargs, ensure_ascii=False, default=str))
        return RequestPlan(
            kwargs=kwargs, sent=frozenset(sent), stream=stream, prompt_chars=prompt_chars, options=options
        )

    def _output_config(
        self, request: LLMRequest, capabilities: Capabilities, options: dict[str, Any]
    ) -> dict[str, Any]:
        config: dict[str, Any] = {}
        effort = self._effort(request)
        if effort is not None and capabilities.reasoning_control == "output_config":
            config["effort"] = effort
            options["effort"] = True
        if request.response_schema is not None and capabilities.json_schema:
            try:
                schema = to_anthropic_strict(request.response_schema)
            except SchemaNotStrictable:
                return config
            config["format"] = {"type": "json_schema", "schema": schema}
            options["structured"] = "json_schema"
        return config

    # ------------------------------------------------------------------ hooks

    def _create(self, plan: RequestPlan) -> Coroutine[Any, Any, Any]:
        sdk = self._sdk(plan.options["auth_style"], plan.options["api_version"])
        kwargs = {**plan.kwargs, "stream": True} if plan.stream else dict(plan.kwargs)
        create: Any
        if plan.options.get("fallbacks"):
            create = sdk.beta.messages.create
            kwargs["fallbacks"] = "default"
            kwargs["betas"] = [FALLBACK_BETA]
        else:
            create = sdk.messages.create
        coroutine: Coroutine[Any, Any, Any] = create(**kwargs)
        return coroutine

    def _accumulator(self, plan: RequestPlan, capabilities: Capabilities) -> AnthropicStreamAccumulator:
        return AnthropicStreamAccumulator(
            think_tags=capabilities.reasoning_output in ("auto", "think_tags"), prompt_chars=plan.prompt_chars
        )

    def _turn(self, accumulator: AnthropicStreamAccumulator) -> TurnRecord:
        return TurnRecord(
            native=accumulator.native_content(),
            model=accumulator.model,
            fallback_model=accumulator.fallback_model,
            void_tool_calls=accumulator.void_tool_calls,
        )

    def _degrade(self, param: str, plan: RequestPlan, error: ProviderError) -> dict[str, Any]:
        if param == "output_config":
            detail = f"{error.param or ''} {error.provider_message}".lower()
            has_format = plan.options.get("structured") == "json_schema"
            has_effort = bool(plan.options.get("effort"))
            flags: dict[str, Any] = {}
            if has_format and ("format" in detail or "schema" in detail or not has_effort):
                flags["json_schema"] = False
            if has_effort and ("effort" in detail or not has_format):
                flags["reasoning_control"] = "none"
            if not flags:
                flags = {"json_schema": False, "reasoning_control": "none"}
            return flags
        if param in ("thinking", "signature", "redacted_thinking"):
            if param == "thinking" and "thinking" in plan.kwargs:
                return {"thinking": "default"}
            return {"reasoning_replay": "none"} if plan.options.get("replayed_thinking") else {}
        if param == "anthropic-version":
            return {"anthropic_version": LEGACY_API_VERSION}
        return dict(_DEGRADE_FLAGS.get(param, {}))

    async def _fetch_models(self) -> Any:
        capabilities = self.capabilities
        get: Any = self._sdk(capabilities.auth_style, capabilities.anthropic_version).get
        response: httpx2.Response = await get(
            "/v1/models", cast_to=httpx2.Response, options={"params": {"limit": _MODEL_PAGE_SIZE}}
        )
        return response.json()


def _append_instruction(messages: list[dict[str, Any]], instruction: str) -> None:
    """Add ``instruction`` as the last text of the final user turn (after any tool results)."""
    last = messages[-1] if messages else None
    if last is None or last["role"] != "user":
        messages.append({"role": "user", "content": instruction})
    elif isinstance(last["content"], str):
        last["content"] = f"{last['content']}\n\n{instruction}"
    else:
        last["content"].append({"type": "text", "text": instruction})

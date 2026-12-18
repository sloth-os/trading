"""OpenAI-compatible Chat Completions client (``POST {base}/chat/completions``).

The official ``openai`` SDK is used strictly as a wire client: no SDK retries, explicit timeouts, key
and base URL, the shared guarded HTTP client, raw stream iteration through
:class:`~app.llm.accumulators.OpenAIStreamAccumulator`. The request is the lowest common denominator
(``model``, ``messages``, an output limit, ``stream``); every other parameter is sent only when a
capability flag allows it and is dropped again when the endpoint rejects it by name.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Coroutine, Mapping
from typing import Any

import httpx2
from openai import AsyncOpenAI

from app.llm.accumulators import OpenAIStreamAccumulator
from app.llm.capabilities import Capabilities
from app.llm.errors import ProviderError
from app.llm.parsing import loads_strict
from app.llm.schema import SchemaNotStrictable, to_openai_strict
from app.llm.types import PROTOCOL_OPENAI, LLMRequest, Message, ToolResultPart
from app.llm.wire import (
    EMPTY_CONTENT,
    RequestPlan,
    SafeIds,
    TurnRecord,
    WireClient,
    repair_history,
    tool_choice_instruction,
)

__all__ = ["OpenAIChatClient"]

_REASONING_KEYS = ("reasoning_content", "reasoning", "reasoning_details")
_OPENING_USER_TURN = "(continue)"
_SCHEMA_NAME = re.compile(r"[^a-zA-Z0-9_-]+")
_SENT_TOOL_CHOICES = ("none", "required")

#: Flags to learn when the endpoint rejects a parameter that maps to exactly one flag.
_DEGRADE_FLAGS: dict[str, dict[str, Any]] = {
    "stream_options": {"stream_usage": "none"},
    "parallel_tool_calls": {"parallel_tool_calls_param": False},
    "tool_choice": {"tool_choice_modes": frozenset({"auto"})},
    "temperature": {"sampling_params": False},
    "stop": {"stop_param": False},
    "reasoning_effort": {"reasoning_control": "none"},
    "developer": {"system_role": "system"},
    "reasoning_content": {"reasoning_replay": "none"},
}


def _result_content(part: ToolResultPart) -> str:
    """Tool result text. The protocol has no error flag, so failures travel as ``{"error": ...}``."""
    content = part.content or EMPTY_CONTENT
    if not part.is_error:
        return content
    try:
        parsed = loads_strict(content)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict) and "error" in parsed:
        return content
    return json.dumps({"error": content}, ensure_ascii=False)


def _append_instruction(messages: list[dict[str, Any]], instruction: str) -> None:
    """Add ``instruction`` to the last user turn (or as a new one after tool results)."""
    last = messages[-1] if messages else None
    if last is not None and last["role"] == "user" and isinstance(last["content"], str):
        last["content"] = f"{last['content']}\n\n{instruction}"
    else:
        messages.append({"role": "user", "content": instruction})


class OpenAIChatClient(WireClient[OpenAIStreamAccumulator]):
    """:class:`~app.llm.types.LLMClient` for OpenAI-compatible endpoints."""

    protocol = PROTOCOL_OPENAI

    def _sdk(self) -> AsyncOpenAI:
        key = self._api_key()
        headers = {"api-key": key} if self.capabilities.auth_style == "api-key" else None
        return AsyncOpenAI(
            api_key=key,
            base_url=self.endpoint.base_url,
            organization=None,
            project=None,
            max_retries=0,
            timeout=self._timeout,
            default_headers=headers,
            http_client=self._http,
        )

    # ------------------------------------------------------------------ rendering

    def _assistant_turn(self, message: Message, capabilities: Capabilities, ids: SafeIds) -> dict[str, Any] | None:
        native = message.native
        if native is not None and self._is_replayable(message) and isinstance(native.payload, Mapping):
            turn = copy.deepcopy(dict(native.payload))
            turn["role"] = "assistant"
            calls = [call for call in turn.get("tool_calls") or [] if isinstance(call, dict)]
            replay = capabilities.reasoning_replay
            if replay == "none" or (replay == "required_with_tools" and not calls):
                for key in _REASONING_KEYS:
                    turn.pop(key, None)
            for call in calls:
                ids.native(str(call.get("id") or ""))
            return turn if turn.get("content") or calls else None
        text = message.text
        tool_calls = message.tool_calls
        if not text and not tool_calls:
            return None
        rebuilt: dict[str, Any] = {"role": "assistant", "content": text or None}
        if tool_calls:
            rebuilt["tool_calls"] = [
                {
                    "id": ids.rebuilt(call.id),
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(call.args, separators=(",", ":"), ensure_ascii=False),
                    },
                }
                for call in tool_calls
            ]
        return rebuilt

    def render_messages(self, request: LLMRequest, capabilities: Capabilities) -> list[dict[str, Any]]:
        """The ``messages`` array: one leading system message, alternating turns, one ``tool`` message
        per tool call in call order."""
        ids = SafeIds()
        rendered: list[dict[str, Any]] = []
        for message in repair_history(request.messages):
            if message.role == "user":
                text = message.text or EMPTY_CONTENT
                if rendered and rendered[-1]["role"] == "user":
                    rendered[-1]["content"] = f"{rendered[-1]['content']}\n\n{text}"
                else:
                    rendered.append({"role": "user", "content": text})
            elif message.role == "assistant":
                turn = self._assistant_turn(message, capabilities, ids)
                if turn is not None:
                    rendered.append(turn)
            else:
                rendered.extend(
                    {"role": "tool", "tool_call_id": ids.result(part.tool_call_id), "content": _result_content(part)}
                    for part in message.parts
                    if isinstance(part, ToolResultPart)
                )
        if not rendered or rendered[0]["role"] != "user":
            rendered.insert(0, {"role": "user", "content": _OPENING_USER_TURN})
        if request.system:
            rendered.insert(0, {"role": capabilities.system_role, "content": request.system})
        return rendered

    def _tools(self, request: LLMRequest, strict: bool) -> tuple[list[dict[str, Any]], bool]:
        tools: list[dict[str, Any]] = []
        any_strict = False
        for spec in request.tools:
            function: dict[str, Any] = {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.input_schema,
            }
            if strict:
                try:
                    function["parameters"] = to_openai_strict(spec.input_schema)
                except SchemaNotStrictable:
                    pass
                else:
                    function["strict"] = True
                    any_strict = True
            tools.append({"type": "function", "function": function})
        return tools, any_strict

    def _plan(self, request: LLMRequest, capabilities: Capabilities, *, stream: bool) -> RequestPlan:
        if request.tools and not capabilities.tools:
            raise self._tools_unsupported()
        messages = self.render_messages(request, capabilities)
        limit_param = capabilities.max_tokens_param
        kwargs: dict[str, Any] = {
            "model": self.endpoint.model,
            "messages": messages,
            limit_param: self._output_limit(request, capabilities),
        }
        sent = {limit_param}
        options: dict[str, Any] = {}
        if request.system and capabilities.system_role == "developer":
            sent.add("developer")
        if any(key in turn for turn in messages if turn["role"] == "assistant" for key in _REASONING_KEYS):
            sent.add("reasoning_content")
        if stream and capabilities.stream_usage == "stream_options":
            kwargs["stream_options"] = {"include_usage": True}
            sent.add("stream_options")
        if request.tools:
            kwargs["tools"], options["strict_tools"] = self._tools(request, capabilities.strict_tools)
            sent.add("tools")
            if options["strict_tools"]:
                sent.add("strict")
            if request.tool_choice in _SENT_TOOL_CHOICES:
                if request.tool_choice in capabilities.tool_choice_modes:
                    kwargs["tool_choice"] = request.tool_choice
                    sent.add("tool_choice")
                else:
                    _append_instruction(messages, tool_choice_instruction(request.tool_choice))
            if not request.parallel_tool_calls and capabilities.parallel_tool_calls_param:
                kwargs["parallel_tool_calls"] = False
                sent.add("parallel_tool_calls")
        if request.response_schema is not None:
            self._plan_structured(request, capabilities, kwargs, sent, options)
        effort = self._effort(request)
        if effort is not None and capabilities.reasoning_control == "reasoning_effort":
            kwargs["reasoning_effort"] = effort
            sent.add("reasoning_effort")
        temperature = self._temperature(request)
        if temperature is not None and capabilities.sampling_params:
            kwargs["temperature"] = temperature
            sent.add("temperature")
        if request.stop and capabilities.stop_param:
            kwargs["stop"] = list(request.stop)
            sent.add("stop")
        prompt_chars = len(json.dumps(kwargs, ensure_ascii=False, default=str))
        return RequestPlan(
            kwargs=kwargs, sent=frozenset(sent), stream=stream, prompt_chars=prompt_chars, options=options
        )

    def _plan_structured(
        self,
        request: LLMRequest,
        capabilities: Capabilities,
        kwargs: dict[str, Any],
        sent: set[str],
        options: dict[str, Any],
    ) -> None:
        """Native structured output: ``json_schema`` where flagged, else JSON mode, else nothing (the
        caller's prompt carries the instruction)."""
        schema = request.response_schema
        if schema is None:
            return
        if capabilities.json_schema:
            name = _SCHEMA_NAME.sub("_", request.response_schema_name)[:64] or "result"
            json_schema: dict[str, Any] = {"name": name, "schema": schema}
            if capabilities.json_schema_strict:
                try:
                    json_schema["schema"] = to_openai_strict(schema)
                except SchemaNotStrictable:
                    pass
                else:
                    json_schema["strict"] = True
                    options["strict_schema"] = True
                    sent.add("strict")
            kwargs["response_format"] = {"type": "json_schema", "json_schema": json_schema}
            sent.update(("response_format", "json_schema"))
            options["structured"] = "json_schema"
        elif capabilities.json_object:
            kwargs["response_format"] = {"type": "json_object"}
            sent.add("response_format")
            options["structured"] = "json_object"

    # ------------------------------------------------------------------ hooks

    def _create(self, plan: RequestPlan) -> Coroutine[Any, Any, Any]:
        create: Any = self._sdk().chat.completions.create
        kwargs = {**plan.kwargs, "stream": True} if plan.stream else plan.kwargs
        coroutine: Coroutine[Any, Any, Any] = create(**kwargs)
        return coroutine

    def _accumulator(self, plan: RequestPlan, capabilities: Capabilities) -> OpenAIStreamAccumulator:
        return OpenAIStreamAccumulator(
            think_tags=capabilities.reasoning_output in ("auto", "think_tags"), prompt_chars=plan.prompt_chars
        )

    def _turn(self, accumulator: OpenAIStreamAccumulator) -> TurnRecord:
        return TurnRecord(native=accumulator.native_message(), model=accumulator.model)

    def _degrade(self, param: str, plan: RequestPlan, error: ProviderError) -> dict[str, Any]:
        if param in ("max_tokens", "max_completion_tokens"):
            other = "max_completion_tokens" if param == "max_tokens" else "max_tokens"
            return {"max_tokens_param": other} if param in plan.kwargs else {}
        if param in ("response_format", "json_schema"):
            structured = plan.options.get("structured")
            return {structured: False} if structured else {}
        if param == "strict":
            flags: dict[str, Any] = {}
            if plan.options.get("strict_tools"):
                flags["strict_tools"] = False
            if plan.options.get("strict_schema"):
                flags["json_schema_strict"] = False
            return flags
        return dict(_DEGRADE_FLAGS.get(param, {}))

    async def _fetch_models(self) -> Any:
        get: Any = self._sdk().get
        response: httpx2.Response = await get("/models", cast_to=httpx2.Response)
        return response.json()

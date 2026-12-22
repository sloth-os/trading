"""Structured output: one validated Pydantic object from any endpoint.

The ladder (``docs/research/04-llm-api-compatibility.md`` §7.5):

1. **native JSON schema** where the endpoint is flagged for it (``response_format`` json_schema on the
   OpenAI protocol, ``output_config.format`` on the Anthropic protocol);
2. **JSON mode** (OpenAI protocol): the schema is pasted into the prompt;
3. **prompt plus extraction**: no special parameter at all.

The starting rung comes from the client's capability flags. The wire clients step down by themselves
when an endpoint rejects the parameter; this module notices the new rung and asks again with the schema
in the prompt. After every rung the answer is validated by the application: one retry with a doubled,
bounded output limit when the answer was cut off, then ``max_repairs`` repair turns that feed the
validation errors back. A refusal is a normal outcome (:class:`Refused`), never retried.

"Force a tool call" is deliberately not a rung: it is impossible on current Claude models and the least
portable parameter elsewhere.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from app.llm.capabilities import Capabilities, capabilities_for, structured_output_mode
from app.llm.parsing import JSONExtractError, extract_json
from app.llm.schema import SchemaNotStrictable, inline_refs, to_anthropic_strict
from app.llm.types import (
    PROTOCOL_ANTHROPIC,
    EventSink,
    LLMClient,
    LLMError,
    LLMErrorKind,
    LLMRequest,
    LLMResult,
    Message,
    StopReason,
    Usage,
)

__all__ = [
    "MAX_OUTPUT_TOKENS_CEILING",
    "Refused",
    "StructuredError",
    "response_schema",
    "schema_violations",
    "structured",
]

#: Upper bound of the doubled output limit of the truncation retry.
MAX_OUTPUT_TOKENS_CEILING = 32_768

_MODE_NATIVE = "json_schema"
_MODE_JSON = "json_object"
_MODE_PROMPT = "prompt"
_DEFAULT_SCHEMA_NAME = "result"
_MAX_PAUSES = 2
_MAX_DESCENTS = 2
_MAX_REPORTED_PROBLEMS = 20
_MAX_PROBLEM_CHARS = 300

_NATIVE_INSTRUCTION = (
    "Answer with a single JSON object that matches the response schema. No prose and no code fences around it."
)
_PROMPT_INSTRUCTION = (
    "Answer with a single JSON object and nothing else: no prose and no code fences around it. "
    "The object must be valid against this JSON Schema:\n"
)
_REPAIR_INSTRUCTION = (
    "Your previous answer was not accepted:\n{problems}\nSend the complete corrected JSON object and nothing else."
)


@dataclass(frozen=True, slots=True)
class Refused:
    """The model declined to answer. ``text`` is whatever it said instead (possibly empty)."""

    text: str = ""
    raw_reason: str = ""


class StructuredError(LLMError):
    """``output_truncated`` or ``structured_output``: the ladder ended without a valid object.

    ``raw_text`` is the last model output, ``usage`` the tokens spent on every attempt, ``problems`` the
    validation messages of the last attempt and ``result`` the last upstream result.
    """

    def __init__(
        self,
        kind: LLMErrorKind,
        message: str,
        *,
        raw_text: str,
        usage: Usage,
        result: LLMResult | None = None,
        problems: Sequence[str] = (),
    ) -> None:
        super().__init__(kind, message, raw_text=raw_text)
        self.usage = usage
        self.result = result
        self.problems = list(problems)


def response_schema(model_cls: type[BaseModel]) -> dict[str, Any]:
    """The JSON Schema of a Pydantic model with local references inlined (recursive models keep theirs)."""
    raw = model_cls.model_json_schema()
    try:
        return inline_refs(raw)
    except SchemaNotStrictable:
        return raw


# --------------------------------------------------------------------------------------------------
# A small JSON Schema checker (the portable subset and what Pydantic emits around it)
# --------------------------------------------------------------------------------------------------


def schema_violations(
    schema: Mapping[str, Any], value: Any, *, bounds: bool = False, limit: int = _MAX_REPORTED_PROBLEMS
) -> list[str]:
    """Why ``value`` does not match ``schema``; empty when it does.

    Checks types, ``required``, ``additionalProperties``, ``enum`` / ``const``, nested objects and
    arrays, ``anyOf`` / ``oneOf`` / ``allOf`` and local ``$ref``. Numeric, length and item-count bounds
    are checked only with ``bounds=True``: in tool schemas they are guidance for the model, and the
    application validates arguments again with its own models.
    """
    problems: list[str] = []
    _check(schema, schema, value, "", bounds, problems, 0)
    if len(problems) > limit:
        return [*problems[:limit], f"… and {len(problems) - limit} more problems"]
    return problems


_JSON_TYPES: dict[str, Callable[[Any], bool]] = {
    "object": lambda value: isinstance(value, dict),
    "array": lambda value: isinstance(value, list),
    "string": lambda value: isinstance(value, str),
    "boolean": lambda value: isinstance(value, bool),
    "null": lambda value: value is None,
    "number": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool),
    "integer": lambda value: (
        (isinstance(value, int) and not isinstance(value, bool)) or (isinstance(value, float) and value.is_integer())
    ),
}
_MAX_CHECK_DEPTH = 32


def _local_ref(root: Mapping[str, Any], reference: str) -> Mapping[str, Any] | None:
    if not reference.startswith("#/"):
        return None
    node: Any = root
    for token in reference[2:].split("/"):
        node = node.get(token.replace("~1", "/").replace("~0", "~")) if isinstance(node, Mapping) else None
    return node if isinstance(node, Mapping) else None


def _check(
    root: Mapping[str, Any], node: Any, value: Any, path: str, bounds: bool, problems: list[str], depth: int
) -> None:
    if not isinstance(node, Mapping) or depth > _MAX_CHECK_DEPTH:
        return
    where = path or "(root)"
    reference = node.get("$ref")
    if isinstance(reference, str):
        target = _local_ref(root, reference)
        if target is not None:
            _check(root, target, value, path, bounds, problems, depth + 1)
    for part in node.get("allOf") or ():
        _check(root, part, value, path, bounds, problems, depth + 1)
    for keyword in ("anyOf", "oneOf"):
        branches = node.get(keyword)
        if isinstance(branches, list) and branches:
            attempts: list[list[str]] = []
            for branch in branches:
                found: list[str] = []
                _check(root, branch, value, path, bounds, found, depth + 1)
                attempts.append(found)
            if all(attempts):
                attempts.sort(key=len)
                problems.extend(attempts[0])
    if "const" in node and value != node["const"]:
        problems.append(f"{where}: must be {json.dumps(node['const'])}")
    options = node.get("enum")
    if isinstance(options, list) and value not in options:
        problems.append(f"{where}: must be one of {json.dumps(options)}")
    kinds = node.get("type")
    names = [kinds] if isinstance(kinds, str) else [kind for kind in kinds or () if isinstance(kind, str)]
    if names and not any(_JSON_TYPES.get(name, lambda _: True)(value) for name in names):
        problems.append(f"{where}: expected {' or '.join(names)}, got {_type_name(value)}")
        return
    if isinstance(value, dict):
        _check_object(root, node, value, path, bounds, problems, depth)
    elif isinstance(value, list):
        if bounds:
            _check_size(node, len(value), "minItems", "maxItems", "items", where, problems)
        items = node.get("items")
        for index, item in enumerate(value):
            _check(root, items, item, f"{path}[{index}]", bounds, problems, depth + 1)
    elif bounds and isinstance(value, str):
        _check_size(node, len(value), "minLength", "maxLength", "characters", where, problems)
    elif bounds and isinstance(value, (int, float)) and not isinstance(value, bool):
        _check_range(node, value, where, problems)


def _check_object(
    root: Mapping[str, Any],
    node: Mapping[str, Any],
    value: dict[Any, Any],
    path: str,
    bounds: bool,
    problems: list[str],
    depth: int,
) -> None:
    where = path or "(root)"
    properties = node.get("properties")
    known: Mapping[str, Any] = properties if isinstance(properties, Mapping) else {}
    for name in node.get("required") or ():
        if name not in value:
            problems.append(f"{where}: missing required property {name!r}")
    extra = node.get("additionalProperties")
    for name, item in value.items():
        child = f"{path}.{name}" if path else str(name)
        if name in known:
            _check(root, known[name], item, child, bounds, problems, depth + 1)
        elif extra is False:
            problems.append(f"{where}: unknown property {name!r}")
        elif isinstance(extra, Mapping):
            _check(root, extra, item, child, bounds, problems, depth + 1)


def _check_size(
    node: Mapping[str, Any], size: int, low_key: str, high_key: str, unit: str, where: str, problems: list[str]
) -> None:
    low, high = node.get(low_key), node.get(high_key)
    if isinstance(low, int) and size < low:
        problems.append(f"{where}: needs at least {low} {unit}")
    if isinstance(high, int) and size > high:
        problems.append(f"{where}: allows at most {high} {unit}")


def _check_range(node: Mapping[str, Any], value: float, where: str, problems: list[str]) -> None:
    checks: tuple[tuple[str, Callable[[float, float], bool], str], ...] = (
        ("minimum", lambda number, bound: number >= bound, ">="),
        ("maximum", lambda number, bound: number <= bound, "<="),
        ("exclusiveMinimum", lambda number, bound: number > bound, ">"),
        ("exclusiveMaximum", lambda number, bound: number < bound, "<"),
    )
    for keyword, accepts, symbol in checks:
        bound = node.get(keyword)
        if isinstance(bound, (int, float)) and not isinstance(bound, bool) and not accepts(value, bound):
            problems.append(f"{where}: must be {symbol} {bound}")


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, str):
        return "string"
    return "number"


# --------------------------------------------------------------------------------------------------
# The ladder
# --------------------------------------------------------------------------------------------------


def _validation_problems(error: ValidationError) -> list[str]:
    problems: list[str] = []
    for item in error.errors(include_url=False, include_context=False, include_input=False):
        location = ".".join(str(piece) for piece in item["loc"]) or "(root)"
        problems.append(f"{location}: {item['msg']}"[:_MAX_PROBLEM_CHARS])
    if len(problems) > _MAX_REPORTED_PROBLEMS:
        extra = len(problems) - _MAX_REPORTED_PROBLEMS
        return [*problems[:_MAX_REPORTED_PROBLEMS], f"… and {extra} more problems"]
    return problems


def _capabilities(client: LLMClient) -> Capabilities:
    flags = getattr(client, "capabilities", None)
    return flags if isinstance(flags, Capabilities) else capabilities_for(client.endpoint)


def _has_native_form(protocol: str, schema: dict[str, Any]) -> bool:
    """Whether the protocol's schema parameter can carry ``schema``. The Anthropic protocol only has a
    strict form; the OpenAI protocol also takes a schema as it is."""
    if protocol != PROTOCOL_ANTHROPIC:
        return True
    try:
        to_anthropic_strict(schema)
    except SchemaNotStrictable:
        return False
    return True


async def structured[M: BaseModel](
    client: LLMClient,
    request: LLMRequest,
    model_cls: type[M],
    *,
    max_repairs: int = 1,
    on_event: EventSink | None = None,
    check: Callable[[M], Sequence[str] | Awaitable[Sequence[str]]] | None = None,
    on_result: Callable[[LLMResult], None] | None = None,
) -> tuple[M | Refused, LLMResult]:
    """Ask for one object of type ``model_cls``.

    ``request`` carries the conversation, the system prompt and the limits; it must not offer tools.
    Its ``response_schema`` defaults to the model's JSON Schema and its ``response_schema_name`` to the
    model's class name. ``check`` adds semantic validation: the problems it returns for a parsed object
    are fed back to the model exactly like schema errors; a slow check is a coroutine function.
    ``on_result`` sees every upstream result (one per model request, for usage accounting).

    Returns ``(instance, result)`` or ``(Refused, result)``; ``result`` is the last upstream result with
    usage, attempts, duration and degraded parameters accumulated over all requests of the call. The
    repaired conversation is not returned: append ``result.message`` to continue it.

    Raises :class:`StructuredError` with kind ``output_truncated`` (still cut off after the retry with a
    doubled limit) or ``structured_output`` (still invalid after the repair turns), and whatever
    :class:`LLMError` the client raises.
    """
    if request.tools:
        raise ValueError("structured() does not combine with tools: use run_tool_loop and a final structured call")
    if max_repairs < 0:
        raise ValueError("max_repairs must not be negative")
    schema = request.response_schema if request.response_schema is not None else response_schema(model_cls)
    name = request.response_schema_name
    if name == _DEFAULT_SCHEMA_NAME:
        name = model_cls.__name__
    schema_text = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    protocol = client.endpoint.protocol

    messages = list(request.messages)
    limit = request.max_output_tokens
    truncation_retried = False
    forced_prompt = not _has_native_form(protocol, schema)
    repairs_left = max_repairs
    pauses = 0
    descents = 0
    usage = Usage()
    attempts = 0
    duration_ms = 0
    degraded: set[str] = set()

    def current_mode() -> str:
        return _MODE_PROMPT if forced_prompt else structured_output_mode(protocol, _capabilities(client))

    def build(mode: str) -> LLMRequest:
        instruction = _NATIVE_INSTRUCTION if mode == _MODE_NATIVE else _PROMPT_INSTRUCTION + schema_text
        return dataclasses.replace(
            request,
            messages=list(messages),
            system=f"{request.system}\n\n{instruction}" if request.system else instruction,
            tools=(),
            max_output_tokens=limit,
            response_schema=None if mode == _MODE_PROMPT else schema,
            response_schema_name=name,
        )

    def total(result: LLMResult) -> LLMResult:
        return dataclasses.replace(
            result, usage=usage, attempts=attempts, duration_ms=duration_ms, degraded=sorted(degraded)
        )

    async def validate(text: str) -> tuple[M | None, list[str]]:
        if not text.strip():
            return None, ["The answer was empty."]
        try:
            value = extract_json(text)
        except JSONExtractError:
            return None, ["The answer is not a complete JSON object."]
        try:
            instance = model_cls.model_validate(value)
        except ValidationError as error:
            return None, _validation_problems(error)
        found = check(instance) if check is not None else ()
        if inspect.isawaitable(found):
            found = await found
        issues = [str(issue)[:_MAX_PROBLEM_CHARS] for issue in found]
        return (None, issues[:_MAX_REPORTED_PROBLEMS]) if issues else (instance, [])

    mode = current_mode()
    while True:
        try:
            result = await client.complete(build(mode), on_event=on_event)
        except LLMError as error:
            # An endpoint that rejects the structured-output parameter outright still gets the last rung.
            if error.kind is LLMErrorKind.INVALID_REQUEST and mode != _MODE_PROMPT:
                forced_prompt = True
                mode = _MODE_PROMPT
                continue
            raise
        usage += result.usage
        attempts += result.attempts
        duration_ms += result.duration_ms
        degraded.update(result.degraded)
        if on_result is not None:
            on_result(result)

        if result.stop_reason is StopReason.REFUSAL:
            return Refused(text=result.text, raw_reason=result.raw_reason), total(result)
        if result.stop_reason is StopReason.PAUSE and pauses < _MAX_PAUSES:
            pauses += 1
            messages.append(result.message)
            continue
        if result.stop_reason is StopReason.MAX_TOKENS:
            ceiling = min(
                MAX_OUTPUT_TOKENS_CEILING, _capabilities(client).max_output_tokens or MAX_OUTPUT_TOKENS_CEILING
            )
            doubled = min(limit * 2, ceiling)
            if not truncation_retried and doubled > limit:
                truncation_retried = True
                limit = doubled
                continue
            raise StructuredError(
                LLMErrorKind.OUTPUT_TRUNCATED,
                f"The model's answer was cut off at the output limit of {limit} tokens.",
                raw_text=result.text,
                usage=usage,
                result=total(result),
            )
        if result.stop_reason is StopReason.ERROR:
            raise StructuredError(
                LLMErrorKind.PROTOCOL,
                "The model's answer ended with an error.",
                raw_text=result.text,
                usage=usage,
                result=total(result),
            )

        instance, problems = await validate(result.text)
        if instance is not None:
            return instance, total(result)
        lower = current_mode()
        if lower != mode and descents < _MAX_DESCENTS:
            descents += 1
            # The endpoint rejected the native parameter while this request was in flight, so the
            # model never saw the schema: ask again on the lower rung instead of spending a repair.
            mode = lower
            continue
        if repairs_left == 0:
            raise StructuredError(
                LLMErrorKind.STRUCTURED_OUTPUT,
                "The model did not return valid structured output: " + "; ".join(problems[:3]),
                raw_text=result.text,
                usage=usage,
                result=total(result),
                problems=problems,
            )
        repairs_left -= 1
        messages.append(result.message if result.message.parts else Message.assistant(result.text))
        listed = "\n".join(f"- {problem}" for problem in problems)
        messages.append(Message.user(_REPAIR_INSTRUCTION.format(problems=listed)))

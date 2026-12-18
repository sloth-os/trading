"""Connection test and capability probe for a configured endpoint.

Both run through the production client, so what they report is what the features will experience.

* :func:`test_connection` sends one lowest-common-denominator request and never raises: the report
  carries the mapped error class, a redacted message and a hint a person can act on.
* :func:`probe_capabilities` sends a handful of small requests, politely spaced, and returns the flags
  to store in the ``probed`` capability layer.

The demo provider is answered from its own flags without any request.
"""

from __future__ import annotations

import asyncio
import dataclasses
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.llm.capabilities import Capabilities, capabilities_for, clean_flags, pack_layers, unpack_layers
from app.llm.errors import Redactor
from app.llm.parsing import JSONExtractError, extract_json
from app.llm.structured import schema_violations
from app.llm.types import (
    PROTOCOL_DEMO,
    PROTOCOL_OPENAI,
    EndpointConfig,
    LLMClient,
    LLMError,
    LLMErrorKind,
    LLMRequest,
    LLMResult,
    Message,
    StopReason,
    ToolSpec,
    Usage,
)

__all__ = [
    "PROBE_SPACING_SECONDS",
    "ClientBuilder",
    "ConnectionReport",
    "ProbeReport",
    "ProbeResult",
    "check_connection",
    "hint_for",
    "probe_capabilities",
    "test_connection",
]

#: Pause between two requests of a probe run, and before the alternative-URL attempt.
PROBE_SPACING_SECONDS = 1.0

_TEST_PROMPT = "Reply with the single word OK."
_TEST_OUTPUT_TOKENS = 64
_PROBE_OUTPUT_TOKENS = 256
_MAX_MESSAGE_CHARS = 500

_ECHO_TOOL = ToolSpec(
    name="echo",
    description="Returns the given text unchanged.",
    input_schema={
        "type": "object",
        "properties": {"text": {"type": "string", "description": "The text to return."}},
        "required": ["text"],
        "additionalProperties": False,
    },
)
_ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}
_JSON_PROMPT = 'Return a JSON object with the single key "answer" set to the string "ok". Reply with JSON only.'

_HINTS: dict[LLMErrorKind, str] = {
    LLMErrorKind.AUTH: "Check the API key: the endpoint rejected it. It must belong to this provider and be active.",
    LLMErrorKind.NOT_FOUND: "Check the base URL and the model id: the endpoint does not know this path or model.",
    LLMErrorKind.CONNECTION: "The host could not be reached: check the base URL and that the server is running.",
    LLMErrorKind.EGRESS_BLOCKED: (
        "This destination is blocked by the server's egress policy. Use a public https URL, or ask the "
        "operator to allow this host and port."
    ),
    LLMErrorKind.TIMEOUT: "The endpoint did not answer in time. It may be busy or still loading the model: try again.",
    LLMErrorKind.RATE_LIMIT: "The endpoint is reachable but is rate limiting this key. Try again in a moment.",
    LLMErrorKind.QUOTA: "The endpoint is reachable but the provider account is out of credit or over its limit.",
    LLMErrorKind.OVERLOADED: "The provider is overloaded right now. Try again later.",
    LLMErrorKind.SERVER: "The provider had an internal error. Try again later.",
    LLMErrorKind.INVALID_REQUEST: (
        "The endpoint rejected a minimal request: check the model id and that the chosen protocol "
        "(OpenAI-compatible or Claude-compatible) matches this endpoint."
    ),
    LLMErrorKind.CONTEXT_LENGTH: "The model rejected even a one-line prompt: check the model id.",
    LLMErrorKind.PROTOCOL: (
        "The endpoint answered with something that is not a model response: check that the base URL points "
        "to the API (not a web page) and that the protocol matches."
    ),
    LLMErrorKind.CONFIG: "Check the provider settings: protocol, base URL and model must be set.",
}
_DEFAULT_HINT = "Check the provider settings and try again."
_INCONCLUSIVE_KINDS = frozenset(
    {
        LLMErrorKind.RATE_LIMIT,
        LLMErrorKind.QUOTA,
        LLMErrorKind.OVERLOADED,
        LLMErrorKind.SERVER,
        LLMErrorKind.TIMEOUT,
        LLMErrorKind.CONNECTION,
        LLMErrorKind.PROTOCOL,
        LLMErrorKind.AUTH,
        LLMErrorKind.NOT_FOUND,
        LLMErrorKind.EGRESS_BLOCKED,
        LLMErrorKind.CONFIG,
        LLMErrorKind.CANCELED,
    }
)

ClientBuilder = Callable[[EndpointConfig], LLMClient]
Sleep = Callable[[float], Awaitable[None]]


def hint_for(kind: LLMErrorKind | str) -> str:
    """What a person should check for a failure of this class."""
    try:
        return _HINTS.get(LLMErrorKind(kind), _DEFAULT_HINT)
    except ValueError:
        return _DEFAULT_HINT


@dataclass(frozen=True, slots=True)
class ConnectionReport:
    ok: bool
    latency_ms: int
    #: The model that answered (may differ from the configured one after a provider-side substitution).
    model: str = ""
    error_kind: str | None = None
    status: int | None = None
    #: Redacted, safe to show.
    message: str = ""
    hint: str = ""
    #: A remark about a successful test, for example that the model needs a larger output limit.
    note: str = ""
    #: A base URL that answered when the configured one returned "not found".
    suggested_base_url: str | None = None
    #: Optional parameters the endpoint rejected during the test.
    degraded: list[str] = field(default_factory=list)
    #: Capability flags learned during the test, for the caller to persist.
    learned: dict[str, Any] = field(default_factory=dict)
    usage: Usage = field(default_factory=Usage)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "latency_ms": self.latency_ms,
            "model": self.model,
            "error_kind": self.error_kind,
            "status": self.status,
            "message": self.message,
            "hint": self.hint,
            "note": self.note,
            "suggested_base_url": self.suggested_base_url,
            "degraded": list(self.degraded),
        }


def _test_request() -> LLMRequest:
    return LLMRequest(messages=[Message.user(_TEST_PROMPT)], max_output_tokens=_TEST_OUTPUT_TOKENS)


def _alternative_base_url(endpoint: EndpointConfig) -> str | None:
    """The same OpenAI-compatible URL with or without its ``/v1`` suffix."""
    if endpoint.protocol != PROTOCOL_OPENAI:
        return None
    base = endpoint.base_url.rstrip("/")
    if not base:
        return None
    return base[: -len("/v1")] if base.endswith("/v1") else f"{base}/v1"


def _success(result: LLMResult, latency_ms: int, learned: dict[str, Any]) -> ConnectionReport:
    note = ""
    if result.stop_reason is StopReason.MAX_TOKENS and not result.text.strip():
        note = (
            f"Connected. The model used the whole test limit of {_TEST_OUTPUT_TOKENS} tokens before "
            "answering (reasoning models do): give it a larger output limit."
        )
    elif result.stop_reason is StopReason.REFUSAL:
        note = "Connected. The model declined the test prompt, which is unusual but not a connection problem."
    elif not result.text.strip() and not result.tool_calls:
        note = "Connected, but the model returned an empty answer."
    if result.fallback_model:
        note = f"{note} Answered by {result.fallback_model}.".strip()
    return ConnectionReport(
        ok=True,
        latency_ms=latency_ms,
        model=result.fallback_model or result.model,
        note=note,
        degraded=list(result.degraded),
        learned=learned,
        usage=result.usage,
    )


async def test_connection(
    client: LLMClient,
    *,
    alternative: ClientBuilder | None = None,
    sleep: Sleep = asyncio.sleep,
) -> ConnectionReport:
    """Send one small request through ``client`` and report the outcome. Never raises :class:`LLMError`.

    Success is any well-formed completion; an empty answer that hit the 64-token test limit still
    counts and is explained in ``note``. With ``alternative`` (normally ``factory.client_for``) a
    "not found" on an OpenAI-compatible endpoint is followed, after a pause, by one attempt at the same
    URL with or without ``/v1`` so that the report can suggest the working base URL.
    """
    endpoint = client.endpoint
    redactor = Redactor(endpoint.api_key)
    started = time.monotonic()
    try:
        result = await client.complete(_test_request())
    except LLMError as error:
        latency_ms = int((time.monotonic() - started) * 1000)
        hint = hint_for(error.kind)
        suggestion: str | None = None
        other = _alternative_base_url(endpoint) if error.kind is LLMErrorKind.NOT_FOUND else None
        if other is not None and alternative is not None:
            await sleep(PROBE_SPACING_SECONDS)
            try:
                await alternative(dataclasses.replace(endpoint, base_url=other)).complete(_test_request())
            except LLMError:
                pass
            else:
                suggestion = other
                hint = f"The endpoint answers at {other}: use that as the base URL."
        return ConnectionReport(
            ok=False,
            latency_ms=latency_ms,
            error_kind=error.kind.value,
            status=error.status,
            message=redactor.clean(error.message, limit=_MAX_MESSAGE_CHARS),
            hint=hint,
            suggested_base_url=suggestion,
            learned=_learned_flags(client),
        )
    latency_ms = int((time.monotonic() - started) * 1000)
    if result.stop_reason is StopReason.ERROR:
        return ConnectionReport(
            ok=False,
            latency_ms=latency_ms,
            error_kind=LLMErrorKind.PROTOCOL.value,
            message="The endpoint's answer ended with an error.",
            hint=hint_for(LLMErrorKind.PROTOCOL),
            learned=_learned_flags(client),
        )
    return _success(result, latency_ms, _learned_flags(client))


#: The same function under a name that test runners do not mistake for a test when it is imported.
check_connection = test_connection


def _learned_flags(client: LLMClient) -> dict[str, Any]:
    """The client's learned capability flags as a JSON-serializable dict."""
    learned: dict[str, Any] = pack_layers(learned=client.learned_capabilities()).get("learned", {})
    return learned


# --------------------------------------------------------------------------------------------------
# Capability probe
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ProbeResult:
    name: str  # stream_usage | tools | parallel_tools | json_schema | json_mode
    #: ``None``: not applicable to this endpoint, or inconclusive (transient failure).
    passed: bool | None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class ProbeReport:
    #: Flags established by the probes plus what the clients learned on the way; store them as the
    #: ``probed`` layer: ``pack_layers(probed=report.flags, learned=..., user=...)``.
    flags: dict[str, Any]
    probes: list[ProbeResult]
    usage: Usage = field(default_factory=Usage)
    requests: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "flags": dict(self.flags),
            "probes": [dataclasses.asdict(probe) for probe in self.probes],
            "requests": self.requests,
        }


def _effective(client: LLMClient) -> Capabilities:
    flags = getattr(client, "capabilities", None)
    return flags if isinstance(flags, Capabilities) else capabilities_for(client.endpoint)


class _ProbeRun:
    def __init__(self, client: LLMClient, client_for: ClientBuilder | None, spacing_s: float, sleep: Sleep) -> None:
        self._client = client
        self._client_for = client_for
        self._spacing_s = spacing_s
        self._sleep = sleep
        self._redactor = Redactor(client.endpoint.api_key)
        self.flags: dict[str, Any] = {}
        self.learned: dict[str, Any] = {}
        self.probes: list[ProbeResult] = []
        self.usage = Usage()
        self.requests = 0

    def variant(self, **flags: Any) -> LLMClient | None:
        """A client with ``flags`` switched as given. Without a builder only the configured client is
        available, and only when it already has these flags."""
        if self._client_for is None:
            current = _effective(self._client)
            return self._client if all(getattr(current, name) == value for name, value in flags.items()) else None
        endpoint = self._client.endpoint
        layers = unpack_layers(endpoint.capabilities)
        layers["user"] = {**layers["user"], **flags}
        return self._client_for(dataclasses.replace(endpoint, capabilities=pack_layers(**layers)))

    async def ask(self, client: LLMClient, request: LLMRequest) -> LLMResult | LLMError:
        if self.requests:
            await self._sleep(self._spacing_s)
        self.requests += 1
        try:
            result = await client.complete(request)
        except LLMError as error:
            return error
        finally:
            self.learned.update(_learned_flags(client))
        self.usage += result.usage
        return result

    def record(self, name: str, passed: bool | None, detail: str = "") -> None:
        self.probes.append(ProbeResult(name=name, passed=passed, detail=detail))

    def failure(self, name: str, error: LLMError) -> bool | None:
        """Record a failed request: inconclusive for transient and credential problems, else a no."""
        passed = None if error.kind in _INCONCLUSIVE_KINDS else False
        detail = self._redactor.clean(error.message, limit=_MAX_MESSAGE_CHARS)
        self.record(name, passed, detail if passed is False else f"Inconclusive: {detail}")
        return passed

    async def stream_usage(self) -> None:
        name = "stream_usage"
        if self._client.endpoint.protocol != PROTOCOL_OPENAI:
            self.record(name, None, "Not applicable: this protocol always reports usage.")
            return
        client = self.variant(stream_usage="stream_options")
        if client is None:
            self.record(name, None, "Not probed: usage reporting is switched off for this endpoint.")
            return
        outcome = await self.ask(client, _test_request())
        if isinstance(outcome, LLMError):
            self.failure(name, outcome)
            return
        if outcome.usage.estimated:
            self.flags[name] = "none"
            self.record(name, False, "No usage arrived with the stream: token counts will be estimates.")
        elif _effective(client).stream_usage == "stream_options":
            self.flags[name] = "stream_options"
            self.record(name, True, "Usage arrives when asked for with stream_options.")
        else:
            self.flags[name] = "implicit"
            self.record(name, True, "Usage arrives unasked; stream_options is not accepted.")

    async def tools(self) -> None:
        client = self.variant(tools=True)
        if client is None:
            self.record("tools", None, "Not probed: tools are switched off for this endpoint.")
            return
        prompt = "Call the echo tool with the text ping. Do not answer in prose."
        outcome = await self.ask(client, self._tool_request(prompt))
        if isinstance(outcome, LLMError):
            if self.failure("tools", outcome) is False:
                self.flags["tools"] = False
            return
        good = [call for call in outcome.tool_calls if call.name == _ECHO_TOOL.name and not call.args_error]
        if not good or not _effective(client).tools:
            self.flags["tools"] = False
            self.record("tools", False, "The model did not produce a usable tool call.")
            return
        self.flags["tools"] = True
        self.record("tools", True, "The model called the test tool with parseable arguments.")
        prompt = "Call the echo tool twice in this single turn: once with the text alpha and once with the text beta."
        outcome = await self.ask(client, self._tool_request(prompt))
        if isinstance(outcome, LLMError):
            self.record("parallel_tools", None, "Inconclusive.")
        else:
            parallel = len(outcome.tool_calls) >= 2
            self.record("parallel_tools", parallel, "Informational: two calls in one turn." if parallel else "")

    @staticmethod
    def _tool_request(prompt: str) -> LLMRequest:
        return LLMRequest(messages=[Message.user(prompt)], tools=[_ECHO_TOOL], max_output_tokens=_PROBE_OUTPUT_TOKENS)

    async def structured(self, name: str, flag: str, **variant: Any) -> None:
        client = self.variant(**variant)
        if client is None:
            self.record(name, None, "Not probed: switched off for this endpoint.")
            return
        request = LLMRequest(
            messages=[Message.user(_JSON_PROMPT)],
            response_schema=_ANSWER_SCHEMA,
            response_schema_name="probe_answer",
            max_output_tokens=_PROBE_OUTPUT_TOKENS,
        )
        outcome = await self.ask(client, request)
        if isinstance(outcome, LLMError):
            if self.failure(name, outcome) is False:
                self.flags[flag] = False
            return
        if not getattr(_effective(client), flag):
            self.flags[flag] = False
            self.record(name, False, "The endpoint rejected the parameter.")
            return
        try:
            valid = not schema_violations(_ANSWER_SCHEMA, extract_json(outcome.text))
        except JSONExtractError:
            valid = False
        self.flags[flag] = valid
        self.record(name, valid, "" if valid else "The parameter was accepted but the answer was not valid JSON.")


def _demo_report(client: LLMClient) -> ProbeReport:
    flags = _effective(client)
    values = {
        "stream_usage": flags.stream_usage,
        "tools": flags.tools,
        "json_schema": flags.json_schema,
        "json_object": flags.json_object,
    }
    probes = [ProbeResult(name=name, passed=None, detail="Built-in provider: nothing to probe.") for name in values]
    return ProbeReport(flags=values, probes=probes)


async def probe_capabilities(
    client: LLMClient,
    *,
    client_for: ClientBuilder | None = None,
    spacing_s: float = PROBE_SPACING_SECONDS,
    sleep: Sleep = asyncio.sleep,
) -> ProbeReport:
    """Probe stream usage, tools, native JSON schema and JSON mode with about five small requests,
    ``spacing_s`` apart. Never raises :class:`LLMError`.

    With ``client_for`` (normally ``factory.client_for``) each probe runs on a client whose flag under
    test is switched on, so capabilities that are currently off can be discovered. Without it the probes
    use ``client`` as configured and can only confirm or refute the flags that are on. Transient
    failures leave a flag out of ``flags`` (inconclusive) instead of switching it off.
    """
    if client.endpoint.protocol == PROTOCOL_DEMO:
        return _demo_report(client)
    run = _ProbeRun(client, client_for, spacing_s, sleep)
    await run.stream_usage()
    await run.tools()
    await run.structured("json_schema", "json_schema", json_schema=True)
    if client.endpoint.protocol == PROTOCOL_OPENAI:
        await run.structured("json_mode", "json_object", json_schema=False, json_object=True)
    else:
        run.record("json_mode", None, "Not applicable: JSON mode exists only on the OpenAI protocol.")
    # A flag set by a probe wins over what a client learned while another flag was forced on or off.
    learned = {name: value for name, value in run.learned.items() if name not in ("json_schema", "json_object")}
    flags = {**clean_flags(learned), **run.flags}
    serializable: dict[str, Any] = pack_layers(probed=flags).get("probed", {})
    return ProbeReport(flags=serializable, probes=run.probes, usage=run.usage, requests=run.requests)

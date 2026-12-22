"""The one entry point for model calls.

Every feature (strategy builder, analyst, copilot, agents) talks to a model through
:class:`LLMService`: ``begin`` resolves the provider, then ``complete``, ``structured`` or ``tool_loop``
run the matching flow of :mod:`app.llm`. The service takes a concurrency slot, checks the daily allowance
on shared providers, writes one usage row per upstream request and persists capability flags the client
learned, so none of that can be bypassed or forgotten by a feature.

No database transaction is open while a model is being called.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from pydantic import BaseModel

from app.ai.providers import ProviderService, ResolvedProvider
from app.ai.usage import DEFAULT_SLOT_WAIT_SECONDS, QuotaStatus, UsageMeter, UsageRecord, UsageStatus
from app.llm.retry import BACKGROUND, INTERACTIVE
from app.llm.structured import Refused, StructuredError, structured
from app.llm.toolloop import (
    LoopLimits,
    LoopResult,
    LoopSuspension,
    ToolCallRecord,
    ToolLoop,
    ToolOutcome,
)
from app.llm.types import (
    EventSink,
    LLMClient,
    LLMError,
    LLMErrorKind,
    LLMRequest,
    LLMResult,
    Message,
    StopReason,
    ToolCallPart,
    ToolSpec,
    Usage,
)

__all__ = ["LLMService", "ModelCall"]

log = logging.getLogger(__name__)

#: How long :meth:`LLMService.cancel_user` waits for the cancelled work to store how it ended.
_CANCEL_WAIT_SECONDS: Final = 5.0

#: What went wrong with a shared provider, for users who may use it but not read its connection.
_SHARED_FAILURES: dict[LLMErrorKind, str] = {
    LLMErrorKind.AUTH: "its credentials were rejected",
    LLMErrorKind.NOT_FOUND: "it does not offer the requested model",
    LLMErrorKind.INVALID_REQUEST: "it rejected the request",
    LLMErrorKind.CONTEXT_LENGTH: "the request is too long for the model",
    LLMErrorKind.TOOLS_UNSUPPORTED: "the model does not support tools",
    LLMErrorKind.RATE_LIMIT: "it is receiving too many requests",
    LLMErrorKind.QUOTA: "its credit is used up",
    LLMErrorKind.OVERLOADED: "it is overloaded",
    LLMErrorKind.SERVER: "it reported an internal error",
    LLMErrorKind.TIMEOUT: "it did not answer in time",
    LLMErrorKind.CONNECTION: "it could not be reached",
    LLMErrorKind.EGRESS_BLOCKED: "its address is not allowed by the network policy",
    LLMErrorKind.PROTOCOL: "its answer could not be read",
    LLMErrorKind.CONFIG: "it is not set up correctly",
}


def _presentable(call: ModelCall, error: LLMError) -> LLMError:
    """``error`` as the caller may see it. Messages of the wire layer name the host and quote the
    upstream; for a shared provider those details are for the operator, so they go to the log only."""
    reason = _SHARED_FAILURES.get(error.kind)
    if not call.provider.system or reason is None or isinstance(error, StructuredError):
        return error
    log.warning("shared LLM provider %s failed (%s): %s", call.provider.provider_id, error.kind.value, error.message)
    return LLMError(
        error.kind,
        f"The shared provider {call.provider.name!r} cannot be used right now: {reason}.",
        status=error.status,
        retry_after=error.retry_after,
        retryable=error.retryable,
    )


@dataclass(slots=True)
class ModelCall:
    """One feature-level use of a model: who asks, for which feature, on which endpoint.

    Obtained from :meth:`LLMService.begin`. ``usage`` accumulates over every flow run with this call.
    """

    user_id: int
    feature: str
    provider: ResolvedProvider
    ref_type: str = ""
    ref_id: str = ""
    #: Background work (jobs, agents) retries longer and waits longer for a concurrency slot.
    background: bool = False
    usage: Usage = field(default_factory=Usage)
    #: The model that served the most recent request (differs from ``provider.model`` after a
    #: provider-side substitution).
    served_model: str = ""
    #: The provider put another model in the place of the requested one, at least once. (``served_model`` alone
    #: does not say so: many endpoints answer an alias with the name of a dated version.)
    substituted: bool = False

    @property
    def model(self) -> str:
        return self.served_model or self.provider.model


@dataclass(slots=True)
class _Ledger:
    """Collects what one flow did, for the usage rows written afterwards."""

    results: list[LLMResult] = field(default_factory=list)
    failure: tuple[UsageStatus, str] | None = None
    #: The failure is a verdict on results already collected, not a request of its own.
    failure_is_verdict: bool = False
    #: Set on a shared provider: told about the tokens of every answer.
    on_tokens: Callable[[int], None] | None = None

    def add(self, result: LLMResult) -> None:
        self.results.append(result)
        if self.on_tokens is not None:
            self.on_tokens(result.usage.total)


class LLMService:
    def __init__(
        self,
        providers: ProviderService,
        meter: UsageMeter,
        factory: Callable[[], Any],
        *,
        slot_wait_seconds: float = DEFAULT_SLOT_WAIT_SECONDS,
        background_slot_wait_seconds: float = 300.0,
    ) -> None:
        self.providers = providers
        self.meter = meter
        self._factory = factory
        self._slot_wait = slot_wait_seconds
        self._background_slot_wait = background_slot_wait_seconds
        #: The tasks that are waiting for a model or for a slot, by user.
        self._tasks: dict[int, set[asyncio.Task[Any]]] = {}

    async def cancel_user(self, user_id: int) -> None:
        """Cancel the model work in progress of a user who was disabled or deleted, and wait until it is closed:
        the agent run, copilot turn, strategy build or analysis around the request ends with it."""
        tasks = set(self._tasks.get(user_id, ()))
        for task in tasks:
            if not task.cancelling():
                task.cancel()
        if tasks:
            _done, slow = await asyncio.wait(tasks, timeout=_CANCEL_WAIT_SECONDS)
            if slow:
                log.warning(
                    "%d model task(s) of user %s are still closing after their cancellation", len(slow), user_id
                )

    async def begin(
        self,
        user_id: int,
        feature: str,
        *,
        provider_id: int | None = None,
        model: str | None = None,
        strict: bool = False,
        ref_type: str = "",
        ref_id: str | int = "",
        background: bool = False,
    ) -> ModelCall:
        """Resolve the provider for a call (see :meth:`ProviderService.resolve`) and, on a shared system
        provider, refuse right away when today's allowance is used up."""
        provider = await self.providers.resolve(user_id, provider_id, model=model, strict=strict)
        if provider.metered:
            await self.meter.check_quota(user_id)
        return ModelCall(
            user_id=user_id,
            feature=feature,
            provider=provider,
            ref_type=ref_type,
            ref_id=str(ref_id),
            background=background,
        )

    # ------------------------------------------------------------------ plumbing

    def _rows(self, call: ModelCall, ledger: _Ledger, unfinished: Usage) -> list[UsageRecord]:
        provider = call.provider

        def row(usage: Usage, model: str, duration_ms: int, status: UsageStatus, code: str = "") -> UsageRecord:
            return UsageRecord(
                user_id=call.user_id,
                feature=call.feature,
                protocol=provider.protocol,
                model=model or provider.model,
                provider_id=provider.provider_id,
                shared=provider.metered,
                usage=usage,
                duration_ms=duration_ms,
                status=status,
                error_code=code,
                ref_type=call.ref_type,
                ref_id=call.ref_id,
            )

        rows = [
            row(
                result.usage,
                result.fallback_model or result.model,
                result.duration_ms,
                "refusal" if result.stop_reason is StopReason.REFUSAL else "ok",
            )
            for result in ledger.results
        ]
        if ledger.failure is not None:
            status, code = ledger.failure
            if ledger.failure_is_verdict and rows:
                rows[-1] = dataclasses.replace(rows[-1], status=status, error_code=code)
            else:
                rows.append(row(unfinished, provider.model, 0, status, code))
                return rows
        if unfinished.total:  # attempts that were repeated, or a request given up without an error
            rows.append(row(unfinished, provider.model, 0, "error", "incomplete"))
        return rows

    @contextlib.asynccontextmanager
    async def _admitted(self, call: ModelCall) -> AsyncIterator[None]:
        """Hold a concurrency slot in a task that :meth:`cancel_user` can reach."""
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("a model call needs a task")
        tasks = self._tasks.setdefault(call.user_id, set())
        tasks.add(task)
        try:
            wait = self._background_slot_wait if call.background else self._slot_wait
            async with self.meter.slot(call.user_id, wait_seconds=wait):
                # After the registration: a user who is disabled after this look is reached by cancel_user.
                await self.meter.check_active(call.user_id)
                yield
        finally:
            tasks.discard(task)
            if not tasks and self._tasks.get(call.user_id) is tasks:
                del self._tasks[call.user_id]

    @contextlib.asynccontextmanager
    async def _session(self, call: ModelCall) -> AsyncIterator[tuple[LLMClient, _Ledger, QuotaStatus | None]]:
        """Account and quota check, slot, client; usage rows and learned flags are written when the block ends."""
        ledger = _Ledger()
        if call.provider.metered:
            ledger.on_tokens = functools.partial(self.meter.note_received, call.user_id)
        async with self._admitted(call):
            # After the wait: calls that held the slots meanwhile have used up some of the allowance.
            quota = await self.meter.check_quota(call.user_id) if call.provider.metered else None
            client: LLMClient = self._factory().client_for(
                call.provider.endpoint, retry_policy=BACKGROUND if call.background else INTERACTIVE
            )
            try:
                yield client, ledger, quota
            except StructuredError as error:
                ledger.failure, ledger.failure_is_verdict = ("error", error.kind.value), True
                raise
            except LLMError as error:
                ledger.failure = ("error", error.kind.value)
                shown = _presentable(call, error)
                if shown is error:
                    raise
                raise shown from None
            except asyncio.CancelledError:
                ledger.failure = ("canceled", "")
                raise
            finally:
                for result in ledger.results:
                    call.usage = call.usage + result.usage
                    call.served_model = result.fallback_model or result.model or call.served_model
                    call.substituted = call.substituted or bool(result.fallback_model)
                call.usage = call.usage + client.unfinished_usage()
                await asyncio.shield(self._settle(call, client, ledger))

    async def _settle(self, call: ModelCall, client: LLMClient, ledger: _Ledger) -> None:
        try:
            await self.meter.record(self._rows(call, ledger, client.unfinished_usage()))
        finally:
            if call.provider.metered:
                self.meter.note_recorded(call.user_id, sum(result.usage.total for result in ledger.results))
        await self.providers.record_learned(call.provider.provider_id, client.learned_capabilities())

    # ------------------------------------------------------------------ flows

    async def complete(self, call: ModelCall, request: LLMRequest, *, on_event: EventSink | None = None) -> LLMResult:
        """One model request. Raises :class:`~app.llm.types.LLMError` (already redacted) on failure and
        the 429 errors of the meter."""
        async with self._session(call) as (client, ledger, _quota):
            result = await client.complete(request, on_event=on_event)
            ledger.add(result)
            return result

    async def structured[M: BaseModel](
        self,
        call: ModelCall,
        request: LLMRequest,
        model_cls: type[M],
        *,
        max_repairs: int = 1,
        check: Callable[[M], Sequence[str] | Awaitable[Sequence[str]]] | None = None,
        on_event: EventSink | None = None,
    ) -> tuple[M | Refused, LLMResult]:
        """One object of type ``model_cls`` through the structured-output ladder
        (:func:`app.llm.structured.structured`). Raises ``StructuredError`` / ``LLMError``."""
        async with self._session(call) as (client, ledger, _quota):
            return await structured(
                client,
                request,
                model_cls,
                max_repairs=max_repairs,
                on_event=on_event,
                check=check,
                on_result=ledger.add,
            )

    async def tool_loop(
        self,
        call: ModelCall,
        *,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec],
        execute: Callable[[ToolCallPart], Any],
        limits: LoopLimits | None = None,
        on_event: EventSink | None = None,
        should_cancel: Callable[[], bool] | None = None,
        on_tool: Callable[[ToolCallRecord], None] | None = None,
        max_output_tokens: int = 4096,
        effort: str | None = None,
        temperature: float | None = None,
        suspension: LoopSuspension | None = None,
        resolved: Mapping[str, ToolOutcome] | None = None,
        on_snapshot: Callable[[LoopResult], None] | None = None,
    ) -> LoopResult:
        """One tool-using turn (:class:`app.llm.toolloop.ToolLoop`); with ``suspension`` a suspended turn
        is continued. Provider failures do not raise: they end the turn with ``LoopStop.ERROR``.

        On a shared system provider the turn also ends when today's allowance is used up, by this turn or
        by others of the same user that run beside it. When the calling task is cancelled, ``on_snapshot`` receives the well-formed partial
        turn before the cancellation propagates.
        """
        async with self._session(call) as (client, ledger, quota):
            remaining = None if quota is None else quota.remaining
            end = None if remaining is None else self.meter.received(call.user_id) + remaining
            loop = ToolLoop(
                client,
                system=system,
                messages=messages,
                tools=tools,
                execute=execute,
                limits=limits or LoopLimits(),
                exhausted=lambda: end is not None and self.meter.received(call.user_id) >= end,
                on_event=on_event,
                should_cancel=should_cancel,
                on_tool=on_tool,
                on_result=ledger.add,
                max_output_tokens=max_output_tokens,
                effort=effort,
                temperature=temperature,
                suspension=suspension,
                resolved=resolved,
            )
            try:
                result = await loop.run()
            except asyncio.CancelledError:
                if on_snapshot is not None:
                    on_snapshot(loop.snapshot())
                raise
            if result.error is not None:
                ledger.failure = ("error", result.error.kind.value)
                shown = _presentable(call, result.error)
                if shown is not result.error:
                    result = dataclasses.replace(result, error=shown, notice=shown.message)
            return result

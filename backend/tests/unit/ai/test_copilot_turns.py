"""The copilot: streamed turns, the frozen prefix, permissions, history hygiene, replay and compaction."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import select

from app.ai.copilot import (
    ChatService,
    ChatTurn,
    ThreadContext,
    ThreadCreate,
    ThreadUpdate,
    history_messages,
    visible_text,
)
from app.ai.providers import ProviderUpdate
from app.core.config import Settings
from app.core.errors import AppError, Conflict, NotFound
from app.core.events import Event
from app.db.models import ChatMessage, ChatThread, LLMUsage, TradeProposal
from app.db.postgres import DatabaseUnavailable
from app.db.session import Database
from app.llm.demo import ScriptedClient, ScriptStep
from app.llm.types import LLMError, LLMRequest, LLMResult, StopReason, StreamEvent
from tests.unit.ai.agents_support import Env, assert_well_formed, make_env, names, order_args
from tests.unit.sim.fakes import received

QUOTES = ("get_quotes", {"symbols": ["AAA", "BBB"]})
HISTORY = ("get_price_history", {"symbol": "AAA", "bars": 20, "rows": 0})


@pytest.fixture
async def env(db: Database, settings: Settings) -> AsyncIterator[Env]:
    environment = await make_env(db, settings)
    await environment.stack.add_provider(environment.h.alice)
    yield environment
    await environment.h.sim.stop()


async def _thread(env: Env, *, permission: str = "propose", bound: bool = True, **fields: Any) -> tuple[int, int]:
    account_id = await env.account(env.h.alice)
    context = ThreadContext(account_id=account_id if bound else None, symbol="AAA")
    thread = await env.chat.create_thread(
        env.h.alice,
        ThreadCreate(context=context, trade_permission=permission, **fields),  # type: ignore[arg-type]
    )
    return thread.id, account_id


async def _say(env: Env, thread_id: int, text: str, *steps: Any, user_id: int | None = None) -> list[Event]:
    env.script(*steps)
    turn = await env.chat.begin_turn(user_id or env.h.alice, thread_id, text)
    events: list[Event] = []
    await turn.run(events.append)
    return events


async def _roles(env: Env, thread_id: int) -> list[tuple[str, str]]:
    detail = await env.chat.get_thread(env.h.alice, thread_id)
    return [(row.role, row.stop_reason) for row in detail.messages]


async def test_a_turn_streams_parallel_read_tools_and_a_proposal(env: Env) -> None:
    thread_id, account_id = await _thread(env)
    inbox = env.h.subscribe(env.h.alice)
    events = await _say(
        env,
        thread_id,
        "How are AAA and BBB doing? Buy five AAA.",
        ScriptStep(text="Checking.", tool_calls=[QUOTES, HISTORY]),
        ScriptStep(tool_calls=[("place_order", order_args())]),
        "Proposed: buy 5 AAA.",
    )
    kinds = names(events)
    assert kinds[:2] == ["message.start", "status"] and kinds[-2:] == ["usage", "message.end"]
    assert kinds.count("tool.start") == 3 and kinds.count("tool.end") == 3
    # Both read tools were announced before either result came back: they ran as one parallel step.
    assert kinds.index("tool.end") > [i for i, kind in enumerate(kinds) if kind == "tool.start"][1]
    assert kinds.index("proposal.created") < kinds.index("message.end")
    by_kind = {event.kind: event.data for event in events}
    assert by_kind["message.start"]["thread_id"] == thread_id and "api_key" not in str(by_kind["message.start"])
    assert by_kind["message.end"]["stop_reason"] == "end_turn" and by_kind["usage"]["output_tokens"] > 0
    assert all(event.data["ok"] for event in events if event.kind == "tool.end")
    assert "".join(event.data["text"] for event in events if event.kind == "text.delta").endswith("buy 5 AAA.")
    proposal = by_kind["proposal.created"]
    assert proposal["status"] == "pending" and proposal["account_id"] == account_id
    assert proposal["source_type"] == "chat" and proposal["source_id"] == f"thread:{thread_id}"
    assert proposal["orders"][0]["symbol"] == "AAA" and float(proposal["orders"][0]["qty"]) == 5
    assert Event("proposal", {"proposal_id": proposal["id"], "status": "pending"}, env.h.alice) in received(inbox)
    # Nothing was traded.
    orders, _next = await env.h.sim.orders.list(env.h.alice, account_id)
    assert orders == []

    assert await _roles(env, thread_id) == [
        ("user", ""),
        ("assistant", "tool_use"),
        ("tool", ""),
        ("assistant", "tool_use"),
        ("tool", ""),
        ("assistant", "end_turn"),
    ]
    detail = await env.chat.get_thread(env.h.alice, thread_id)
    assert detail.thread.title == "How are AAA and BBB doing? Buy five AAA."
    assert visible_text(detail.messages[0].parts) == "How are AAA and BBB doing? Buy five AAA."
    assert detail.messages[-1].usage["output_tokens"] > 0

    requests = env.factory.requests
    assert len(requests) == 3 and len({request.system for request in requests}) == 1
    assert requests[0].system.startswith("[feature: chat]")
    first_user = requests[0].messages[0].text
    assert f'"account_id":{account_id}' in first_user and '"symbol":"AAA"' in first_user
    assert '"trade_permission":"propose"' in first_user and '"kind":"live"' in first_user
    assert_well_formed(requests[-1].messages)
    rows = await env.stack.usage_rows()
    assert {(row.feature, row.ref_type, row.ref_id) for row in rows} == {("chat", "thread", str(thread_id))}


async def test_permission_none_refuses_trades_and_the_tool_list_stays_frozen(env: Env) -> None:
    thread_id, _account_id = await _thread(env, permission="none")
    events = await _say(
        env, thread_id, "Buy five AAA.", ScriptStep(tool_calls=[("place_order", order_args())]), "I may not trade here."
    )
    ended = next(event.data for event in events if event.kind == "tool.end")
    assert not ended["ok"] and "switched off" in ended["summary"]
    assert "proposal.created" not in names(events)
    async with env.h.db.read_session() as session:
        assert list(await session.scalars(select(TradeProposal))) == []

    await env.chat.update_thread(env.h.alice, thread_id, ThreadUpdate(trade_permission="propose"))
    events = await _say(
        env, thread_id, "Now buy five AAA.", ScriptStep(tool_calls=[("place_order", order_args())]), "Proposed."
    )
    assert "proposal.created" in names(events)
    tool_lists = {tuple(tool.name for tool in request.tools) for request in env.factory.requests}
    assert len(tool_lists) == 1 and "place_order" in next(iter(tool_lists))
    assert len({request.system for request in env.factory.requests}) == 1
    # A thread can never execute: its permission is none or propose.
    detail = await env.chat.get_thread(env.h.alice, thread_id)
    assert ChatService.trade_permission(detail.thread).value == "propose"


async def test_history_is_well_formed_after_cancellation(env: Env) -> None:
    thread_id, _account_id = await _thread(env)
    env.script(ScriptStep(tool_calls=[QUOTES]), ScriptStep(text="Too late.", delay_s=30.0))
    turn = await env.chat.begin_turn(env.h.alice, thread_id, "Quote AAA and BBB.")
    events: list[Event] = []
    task = asyncio.create_task(turn.run(events.append))
    for _ in range(400):
        await asyncio.sleep(0.01)
        if "tool.end" in names(events):
            break
    with pytest.raises(Conflict) as busy:
        await env.chat.begin_turn(env.h.alice, thread_id, "Second message while busy.")
    with pytest.raises(NotFound):  # another user does not even learn that the thread exists
        await env.chat.delete_thread(env.h.bob, thread_id)
    assert busy.value.code == "thread_busy"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # The completed tool round is kept and the turn is closed by an assistant row.
    assert await _roles(env, thread_id) == [
        ("user", ""),
        ("assistant", "tool_use"),
        ("tool", ""),
        ("assistant", "canceled"),
    ]
    events = await _say(env, thread_id, "Try again.", "AAA is at 157.25.")
    assert names(events)[-1] == "message.end"
    assert_well_formed(env.factory.requests[-1].messages)
    assert len(env.factory.requests[-1].messages) == 5


@pytest.mark.parametrize("stage", ["message.start", "text.delta"])
async def test_a_turn_cancelled_again_and_again_closes_before_the_next_one(
    env: Env, stage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dropped connection cancels its task repeatedly until it ends. The thread stays busy until the turn
    is closed in the database, so the next message cannot slip in between."""
    thread_id, _account_id = await _thread(env)
    append = ChatTurn._append

    async def slow_append(self: ChatTurn, rows: Any, **options: Any) -> list[int]:
        if not options:
            await asyncio.sleep(0.05)  # the closing write
        ids = await append(self, rows, **options)
        await asyncio.sleep(0.05)
        return ids

    monkeypatch.setattr(ChatTurn, "_append", slow_append)
    env.script(ScriptStep(text="A long answer. " * 20_000))
    turn = await env.chat.begin_turn(env.h.alice, thread_id, "Tell me a story.")
    reached = asyncio.Event()

    def watch(event: Event) -> None:
        if event.kind == stage:
            reached.set()

    task = asyncio.create_task(turn.run(watch))
    if stage == "message.start":
        await asyncio.sleep(0.03)  # inside the write of the user's message
    else:
        await reached.wait()
    while not task.done():
        task.cancel()
        await asyncio.sleep(0.005)
    assert (await _roles(env, thread_id)) == [("user", ""), ("assistant", "canceled")]
    await _say(env, thread_id, "Go on.", "Once upon a time.")
    assert (await _roles(env, thread_id))[2:] == [("user", ""), ("assistant", "end_turn")]
    assert_well_formed(env.factory.requests[-1].messages)


@pytest.mark.parametrize("table", [LLMUsage, ChatMessage])
@pytest.mark.parametrize("answer_lost", [True, False])
async def test_an_answer_that_ends_without_a_database_is_kept_and_counted_once(
    env: Env, monkeypatch: pytest.MonkeyPatch, table: type[Any], answer_lost: bool
) -> None:
    """The database goes away when the turn stores its usage or its messages; or it stores them and does not say so."""
    thread_id, _account_id = await _thread(env)
    write_session, attempts = env.h.db.write_session, 0

    @contextlib.asynccontextmanager
    async def unreliable() -> AsyncIterator[Any]:
        nonlocal attempts
        async with write_session() as session:
            yield session
            rows = [*session.new, *session.identity_map.values()]
            roles = [getattr(row, "role", "") for row in rows if isinstance(row, table)]
            ends = bool(roles) and roles != ["user"]
            attempts += ends
            if ends and attempts <= 2 and not answer_lost:
                raise DatabaseUnavailable("away")
        if ends and attempts <= 2 and answer_lost:
            raise DatabaseUnavailable("lost during the commit")

    monkeypatch.setattr("app.db.session._REPEAT_SECONDS", 0.01)
    monkeypatch.setattr(env.h.db, "write_session", unreliable)
    events = await _say(env, thread_id, "Hello.", "Good morning.")
    assert names(events)[-1] == "message.end" and attempts >= 1
    detail = await env.chat.get_thread(env.h.alice, thread_id)
    assert [(row.role, visible_text(row.parts)) for row in detail.messages] == [
        ("user", "Hello."),
        ("assistant", "Good morning."),
    ]
    assert events[-1].data["message_id"] == detail.messages[-1].id
    assert len(await env.stack.usage_rows()) == 1


async def test_history_is_well_formed_after_a_tool_error_and_a_provider_error(env: Env) -> None:
    thread_id, _account_id = await _thread(env)
    events = await _say(
        env,
        thread_id,
        "Look up a symbol that does not exist.",
        ScriptStep(tool_calls=[("get_price_history", {"symbol": "NOPE", "bars": 20, "rows": 0}), ("no_such_tool", {})]),
        "That symbol is unknown.",
    )
    ends = [event.data for event in events if event.kind == "tool.end"]
    assert [end["ok"] for end in ends] == [False, False]
    assert names(events)[-1] == "message.end"

    events = await _say(
        env, thread_id, "And now?", ScriptStep(error=LLMError("server", "upstream exploded", status=500))
    )
    assert names(events)[-1] == "error" and "message.end" not in names(events)
    error = events[-1].data
    assert error["code"] == "llm_upstream_error" and error["details"]["kind"] == "server"
    roles = await _roles(env, thread_id)
    assert roles[-2:] == [("user", ""), ("assistant", "error")]
    detail = await env.chat.get_thread(env.h.alice, thread_id)
    assert "upstream exploded" in detail.messages[-1].error
    # The closing text is the platform's, not the model's: clients that show the error can leave it out.
    assert [part.get("notice") for part in detail.messages[-1].parts] == [True]

    events = await _say(env, thread_id, "Once more.", "Back again.")
    assert events[-1].data["stop_reason"] == "end_turn"
    assert_well_formed(env.factory.requests[-1].messages)


@pytest.mark.parametrize("ending", ["error", "canceled"])
async def test_text_of_an_answer_that_broke_off_is_kept(env: Env, monkeypatch: pytest.MonkeyPatch, ending: str) -> None:
    broken = ScriptedClient([])

    async def break_off(request: LLMRequest, *, on_event: Any = None) -> LLMResult:
        for piece in ("AAA closed ", "at 157"):
            on_event(StreamEvent(type="text", text=piece))
        if ending == "canceled":
            await asyncio.sleep(30)
        raise LLMError("protocol", "the connection broke")

    monkeypatch.setattr(broken, "complete", break_off)
    thread_id, _account_id = await _thread(env)
    with monkeypatch.context() as patched:
        patched.setattr(env.factory, "client_for", lambda endpoint, **_options: broken)
        turn = await env.chat.begin_turn(env.h.alice, thread_id, "Quote AAA.")
        events: list[Event] = []
        task = asyncio.create_task(turn.run(events.append))
        for _ in range(400):
            await asyncio.sleep(0.01)
            if names(events).count("text.delta") == 2:
                break
        if ending == "canceled":
            task.cancel()
        await asyncio.wait([task])
    detail = await env.chat.get_thread(env.h.alice, thread_id)
    closing = detail.messages[-1]
    assert (closing.role, closing.stop_reason) == ("assistant", ending)
    assert closing.parts == [{"type": "text", "text": "AAA closed at 157"}]
    assert ("the connection broke" in closing.error) is (ending == "error")

    # The model sees its broken answer in the next turn.
    await _say(env, thread_id, "Again.", "AAA is at 157.25.")
    replayed = env.factory.requests[-1].messages
    assert_well_formed(replayed)
    assert replayed[1].text == "AAA closed at 157"


async def test_a_refusal_and_a_cut_off_answer_are_states_not_errors(env: Env) -> None:
    thread_id, _account_id = await _thread(env)
    events = await _say(
        env, thread_id, "Do something odd.", ScriptStep(text="I cannot help with that.", stop=StopReason.REFUSAL)
    )
    assert events[-1].kind == "message.end" and events[-1].data["stop_reason"] == "refusal"
    events = await _say(
        env,
        thread_id,
        "Go on.",
        ScriptStep(text="A long answ", tool_calls=[QUOTES], stop=StopReason.MAX_TOKENS),
    )
    assert events[-1].data["stop_reason"] == "max_tokens"
    # The tool call of the cut-off turn was never executed.
    assert "tool.end" not in names(events)
    assert (await _roles(env, thread_id))[-2:] == [("user", ""), ("assistant", "max_tokens")]


async def test_native_payloads_are_replayed_only_to_the_provider_and_model_that_wrote_them(
    db: Database, settings: Settings
) -> None:
    env = await make_env(db, settings, native=True)
    try:
        first = await env.stack.add_provider(env.h.alice, "First")
        second = await env.stack.add_provider(env.h.alice, "Second", default_model="model-y")
        thread_id, _account_id = await _thread(env, provider_id=first)
        await _say(env, thread_id, "Hello.", "Hi from the first provider.")
        await _say(env, thread_id, "Again.", "Still the first provider.")
        replayed = env.factory.requests[-1].messages[1]
        assert replayed.role == "assistant" and replayed.native is not None
        assert replayed.native.payload == {"raw": "Hi from the first provider."}

        await env.chat.update_thread(env.h.alice, thread_id, ThreadUpdate(provider_id=second))
        await _say(env, thread_id, "And on another provider?", "Hello from the second provider.")
        request = env.factory.requests[-1]
        assert env.factory.endpoints[-1].key.startswith(f"p{second}:model-y@")
        assistants = [message for message in request.messages if message.role == "assistant"]
        assert len(assistants) == 2 and all(message.native is None for message in assistants)
        assert assistants[0].text == "Hi from the first provider."

        # The same provider with another model is another endpoint as well.
        await env.chat.update_thread(env.h.alice, thread_id, ThreadUpdate(provider_id=first, model="model-z"))
        await _say(env, thread_id, "And another model?", "Hello from model z.")
        assert all(m.native is None for m in env.factory.requests[-1].messages if m.role == "assistant")
        detail = await env.chat.get_thread(env.h.alice, thread_id)
        stored = [row for row in detail.messages if row.role == "assistant"]
        key = env.factory.endpoints[0].key
        assert stored[0].provider_key == key and stored[0].provider_raw["protocol"] == "openai"
        assert key.startswith(f"p{first}:model-x@")
        assert history_messages(detail.messages, endpoint_key=key)[1].native is not None

        # The same provider row pointed at another host is not the endpoint that wrote those turns.
        await env.stack.providers.update(
            env.h.alice, first, ProviderUpdate(base_url="https://other.example.com/v1", api_key="sk-other-0123456789")
        )
        await env.chat.update_thread(env.h.alice, thread_id, ThreadUpdate(provider_id=first, model="model-x"))
        await _say(env, thread_id, "And after the move?", "Hello from the new host.")
        assert env.factory.endpoints[-1].base_url == "https://other.example.com/v1"
        assert all(m.native is None for m in env.factory.requests[-1].messages if m.role == "assistant")
    finally:
        await env.h.sim.stop()


async def test_a_long_thread_is_compacted_into_a_rolling_summary(db: Database, settings: Settings) -> None:
    env = await make_env(db, settings, chat_options={"context_budget_tokens": 250, "keep_recent_turns": 1})
    try:
        await env.stack.add_provider(env.h.alice)
        thread_id, _account_id = await _thread(env)
        await _say(env, thread_id, "First question about AAA.", "First answer. " * 14)
        await _say(env, thread_id, "Second question about BBB.", "Second answer. " * 14)
        assert not any(request.system.startswith("[feature: chat_summary]") for request in env.factory.requests)

        events = await _say(
            env,
            thread_id,
            "Third question.",
            "The user asked about AAA and BBB.",
            "Third answer. " * 40,
        )
        assert [event.data["stage"] for event in events if event.kind == "status"] == ["compacting", "calling_model"]
        summarizer, request = env.factory.requests[-2], env.factory.requests[-1]
        assert summarizer.system.startswith("[feature: chat_summary]") and not summarizer.tools
        assert "First question about AAA." in summarizer.messages[0].text
        # The request starts from the summary and replays nothing before the kept turn.
        assert [message.role for message in request.messages] == ["user"]
        text = request.messages[0].text
        assert "The user asked about AAA and BBB." in text and "Third question." in text
        assert "First answer." not in text
        detail = await env.chat.get_thread(env.h.alice, thread_id)
        assert detail.thread.summary == "The user asked about AAA and BBB." and detail.thread.summary_upto_seq == 4
        assert len(detail.messages) == 6  # the history itself is append-only: nothing was deleted

        await _say(env, thread_id, "Fourth question.", "Rolling summary.", "Fourth answer.")
        assert "The user asked about AAA and BBB." in env.factory.requests[-2].messages[0].text
        assert_well_formed(env.factory.requests[-1].messages)
    finally:
        await env.h.sim.stop()


async def test_threads_are_private_and_validated(env: Env) -> None:
    thread_id, account_id = await _thread(env)
    bob = env.h.bob
    for attempt in (
        env.chat.get_thread(bob, thread_id),
        env.chat.update_thread(bob, thread_id, ThreadUpdate(title="Mine now")),
        env.chat.delete_thread(bob, thread_id),
        env.chat.begin_turn(bob, thread_id, "Hello"),
        env.chat.create_thread(bob, ThreadCreate(context=ThreadContext(account_id=account_id))),
    ):
        with pytest.raises(NotFound):
            await attempt
    rows, _next = await env.chat.list_threads(bob)
    assert rows == []
    with pytest.raises(AppError) as empty:
        await env.chat.begin_turn(env.h.alice, thread_id, "   ")
    assert empty.value.code == "invalid_message"

    await env.chat.update_thread(env.h.alice, thread_id, ThreadUpdate(title="Renamed", archived=True))
    with pytest.raises(Conflict) as archived:
        await env.chat.begin_turn(env.h.alice, thread_id, "Hello")
    assert archived.value.code == "thread_archived"
    rows, _next = await env.chat.list_threads(env.h.alice, archived=True)
    assert [row.title for row in rows] == ["Renamed"]
    await env.chat.delete_thread(env.h.alice, thread_id)
    async with env.h.db.read_session() as session:
        assert list(await session.scalars(select(ChatThread))) == []


async def test_a_message_goes_only_to_the_provider_the_user_was_told_of(env: Env) -> None:
    """The page names the provider that answers. What another tab or an administrator changed meanwhile must not send
    the text somewhere else."""
    first = (await env.stack.providers.list_for_user(env.h.alice))[0].id
    second = await env.stack.add_provider(env.h.alice, name="Second")
    thread_id, _account_id = await _thread(env)
    await env.stack.providers.update(env.h.alice, second, ProviderUpdate(is_default=True))
    with pytest.raises(Conflict) as changed:
        await env.chat.begin_turn(env.h.alice, thread_id, "How is my account doing?", expected_provider_id=first)
    assert changed.value.code == "provider_changed" and "Second would answer" in changed.value.message
    assert changed.value.details["provider"]["id"] == second and "api_key" not in str(changed.value.details)
    assert env.factory.requests == [] and await _roles(env, thread_id) == []

    turn = await env.chat.begin_turn(env.h.alice, thread_id, "Hello", expected_provider_id=second)
    assert turn.call.provider.provider_id == second


async def test_settings_can_be_saved_while_the_chosen_provider_is_switched_off(env: Env) -> None:
    alice = env.h.alice
    chosen = await env.stack.add_provider(alice, name="Chosen")
    other = await env.stack.add_provider(alice, name="Other")
    thread_id, _account_id = await _thread(env, provider_id=chosen, model="model-z")
    for provider_id in (chosen, other):
        await env.stack.providers.update(alice, provider_id, ProviderUpdate(enabled=False))
    # The dialog sends the whole form: the stored choice is no new one.
    saved = await env.chat.update_thread(
        alice, thread_id, ThreadUpdate(trade_permission="none", provider_id=chosen, model="model-z")
    )
    assert (saved.provider_id, saved.model) == (chosen, "model-z")
    assert ChatService.trade_permission(saved).value == "none"
    with pytest.raises(NotFound):
        await env.chat.update_thread(alice, thread_id, ThreadUpdate(provider_id=other))

"""Helpers of the copilot, proposal and agent unit tests: a simulator harness with scripted market data
and the AI services wired to a scripted model client."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from app.ai.agents import AgentConfig, AgentCreate, AgentService
from app.ai.copilot import ChatService
from app.ai.proposals import ProposalService
from app.ai.schedules import AUTOMATION_KIND, AgentAutomation
from app.core.config import Settings
from app.core.events import Event
from app.db.models import Agent
from app.db.session import Database
from app.llm.demo import ScriptedClient
from app.llm.types import EndpointConfig, LLMRequest, LLMResult, Message, NativeTurn
from app.sim.accounts import AccountCreate
from app.sim.worlds import WorldCreate, WorldView
from app.workbench.strategies import StrategyService
from tests.unit.ai.ai_support import AIStack, FakeFactory, make_stack
from tests.unit.sim.fakes import Harness, make_harness

#: Wall time of the tests: a trading day, 30 minutes into the session.
WALL_NOW = datetime(2024, 12, 2, 15, 0, tzinfo=UTC)
HISTORY_START = date(2024, 1, 2)
REPLAY_START = date(2024, 6, 3)
SESSIONS = 230
SYMBOLS = ("AAA", "BBB", "SPY")
NO_COSTS = {"slippage_bps": "0", "crypto_slippage_bps": "0"}


def price(index: int) -> float:
    """The scripted close of every symbol on session ``index``: a steady climb from 100."""
    return 100.0 + 0.25 * index


class NativeClient(ScriptedClient):
    """A scripted client whose assistant turns carry a provider-native payload, like the wire clients."""

    async def complete(self, request: LLMRequest, *, on_event: Any = None) -> LLMResult:
        result = await super().complete(request, on_event=on_event)
        result.message = Message(
            role="assistant",
            parts=result.message.parts,
            native=NativeTurn(protocol="openai", key=self.endpoint.key, payload={"raw": result.message.text}),
        )
        return result


class NativeFactory(FakeFactory):
    def client_for(self, endpoint: EndpointConfig, **_options: Any) -> ScriptedClient:
        self.endpoints.append(endpoint)
        steps, self.steps = self.steps, []
        client = NativeClient(steps, endpoint=endpoint)
        self.clients.append(client)
        return client


@dataclass
class Env:
    """Everything a test needs: the simulator harness, the scripted model stack and the AI services."""

    h: Harness
    stack: AIStack
    proposals: ProposalService
    chat: ChatService
    agents: AgentService
    automation: AgentAutomation
    notices: list[tuple[int, str, str, int]] = field(default_factory=list)

    @property
    def factory(self) -> FakeFactory:
        return self.stack.factory

    def script(self, *steps: Any) -> None:
        """Queue the model's next turns; the next model session plays them."""
        self.stack.factory.script(*steps)

    async def account(self, user_id: int, world_id: int = 1, cash: str = "10000") -> int:
        detail = await self.h.sim.accounts.create(
            user_id,
            AccountCreate(name="Test", world_id=world_id, starting_cash=Decimal(cash), settings=dict(NO_COSTS)),
        )
        return detail.account.id

    async def replay_world(self, user_id: int) -> WorldView:
        return await self.h.sim.worlds.create(user_id, WorldCreate(start=REPLAY_START))

    async def agent(self, user_id: int, account_id: int, **config: Any) -> Agent:
        config.setdefault("universe", {"symbols": ["AAA", "BBB"]})
        return await self.agents.create(
            user_id,
            AgentCreate(name="Momentum", account_id=account_id, config=AgentConfig.model_validate(config)),
        )


async def make_env(
    db: Database,
    settings: Settings,
    *,
    native: bool = False,
    chat_options: dict[str, Any] | None = None,
    bar_timeout: float | None = None,
) -> Env:
    h = await make_harness(db, settings, WALL_NOW)
    for symbol in SYMBOLS:
        await h.market.add_instrument(symbol)
        h.market.set_bars(symbol, HISTORY_START, [price(i) for i in range(SESSIONS)])
        h.market.set_quote(symbol, price(SESSIONS - 1))
    stack = make_stack(db, settings)
    if native:
        stack.factory = NativeFactory(settings)
        stack.providers._factory = lambda: stack.factory  # type: ignore[attr-defined]
        stack.llm._factory = lambda: stack.factory  # type: ignore[attr-defined]
    notices: list[tuple[int, str, str, int]] = []

    async def notify(user_id: int, kind: str, title: str, body: str, agent_id: int) -> None:
        notices.append((user_id, kind, body, agent_id))

    proposals = ProposalService(db, h.sim, h.bus, clock=h.clock)
    strategies = StrategyService(db, h.market, lambda: settings)  # type: ignore[arg-type]
    chat = ChatService(db, stack.llm, h.sim, proposals, strategies=strategies, clock=h.clock, **(chat_options or {}))
    agents = AgentService(db, stack.llm, h.sim, proposals, h.bus, lambda: settings, notify, clock=h.clock)
    proposals.set_agent_risk(agents.agent_risk)
    automation = AgentAutomation(agents, db, proposals=proposals, clock=h.clock)
    h.sim.automation.register(AUTOMATION_KIND, automation, timeout_seconds=bar_timeout)
    return Env(h=h, stack=stack, proposals=proposals, chat=chat, agents=agents, automation=automation, notices=notices)


def order_args(symbol: str = "AAA", **fields: Any) -> dict[str, Any]:
    """Complete arguments of ``place_order`` (every property of the tool schema is required)."""
    args: dict[str, Any] = {
        "account_id": None,
        "symbol": symbol,
        "side": "buy",
        "quantity": 5,
        "notional": None,
        "order_type": None,
        "limit_price": None,
        "stop_price": None,
        "trail_percent": None,
        "time_in_force": None,
        "rationale": "Test order.",
    }
    args.update(fields)
    return args


def names(events: list[Event]) -> list[str]:
    return [event.kind for event in events]


def assert_well_formed(messages: list[Message]) -> None:
    """A request history: starts with the user, never repeats a role, and every tool call of an
    assistant turn is answered by the tool message that follows it."""
    assert messages and messages[0].role == "user"
    for index, message in enumerate(messages):
        if index:
            assert message.role != messages[index - 1].role, [m.role for m in messages]
        if message.role == "assistant" and message.tool_calls:
            assert index + 1 < len(messages) and messages[index + 1].role == "tool"
            answered = {part.tool_call_id for part in messages[index + 1].parts}  # type: ignore[union-attr]
            assert answered == {call.id for call in message.tool_calls}
        if message.role == "tool":
            assert messages[index - 1].role == "assistant" and messages[index - 1].tool_calls
        if message.role == "assistant":
            assert message.parts


Collector = Callable[[Event], None]

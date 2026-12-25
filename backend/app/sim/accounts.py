"""Paper accounts: creation, valuation, settings, cash movements, reset and closing."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import day_start
from app.core.config import Settings
from app.core.errors import AppError, Conflict, Forbidden, ValidationFailed
from app.core.money import ZERO, D, money
from app.db.models.sim import LIVE_WORLD_ID, Account, CashTransaction, Competition, EquitySnapshot, Fill, Position
from app.db.models.sim import Order as OrderRow
from app.engine import book
from app.engine.types import AccountSettings, AccountState, Effects, Valuation
from app.marketdata.types import CALENDAR_24X7
from app.sim import corporate, snapshots
from app.sim.access import AccountContext, account_row, announce, market_for, mutation, open_account, world_view
from app.sim.account_views import AccountDetail, PositionView, one_account, user_accounts
from app.sim.benchmark_since import account_start, mark_at
from app.sim.competition_rules import automation_allowed, automation_refused
from app.sim.deps import SimDeps
from app.sim.events import account_event
from app.sim.habits import Habits, habits, load_executions
from app.sim.hidden import hidden_accounts
from app.sim.leaderboard_rules import check_books, check_equity, records_of, with_new_record
from app.sim.mapping import (
    AUTOMATION_KEY,
    BENCHMARK_START_KEY,
    RECORDS_KEY,
    SERVICE_KEYS,
    Persisted,
    account_settings,
    automation_claim,
    load_state,
    persist,
)
from app.sim.price_kind import Standstill, standstill
from app.sim.snapshots import KIND_EOD, KIND_INTRADAY, PERFORMANCE_KINDS, Flows, PerformanceReport
from app.sim.worlds import WorldView, authorize_world

__all__ = [
    "EQUITY_RANGES",
    "MAX_STARTING_CASH",
    "AccountCreate",
    "AccountDetail",
    "AccountService",
    "AccountUpdate",
    "PositionView",
    "checked_cash",
    "open_books",
    "validate_settings",
]

MAX_STARTING_CASH: Final = Decimal("1000000000")
MIN_STARTING_CASH: Final = Decimal("1")
_NAME_MAX = 100
_MEMO_MAX = 200
_MAX_REPORT_SNAPSHOTS = 6000
_MAX_REPORT_FILLS = 50_000
_MAX_HABIT_FILLS = 5_000
_MAX_CURVE_POINTS = 6000
#: Seconds that opening an account waits to learn where the benchmark stands.
_BENCHMARK_PATIENCE: Final = 3.0

#: Ranges accepted by :meth:`AccountService.equity`, with the look-back in days (``None`` = computed).
EQUITY_RANGES: Final[dict[str, int | None]] = {
    "1d": 1,
    "1w": 7,
    "1m": 31,
    "3m": 92,
    "6m": 183,
    "ytd": None,
    "1y": 366,
    "all": None,
}
_INTRADAY_RANGES: Final = frozenset({"1d", "1w"})
_COMMISSION_KINDS: Final = ("none", "per_share", "percent", "flat")
_SETTING_KEYS: Final = frozenset(AccountSettings.__slots__)
_ONE = Decimal("1")


@dataclass(frozen=True, slots=True)
class AccountCreate:
    name: str
    world_id: int = LIVE_WORLD_ID
    kind: str = "cash"  # cash | margin
    #: ``None`` = the configured default starting cash.
    starting_cash: Decimal | None = None
    #: Trading rules (see :class:`app.engine.types.AccountSettings`); missing entries take the defaults.
    settings: dict[str, Any] | None = None
    is_public: bool = False


@dataclass(frozen=True, slots=True)
class AccountUpdate:
    name: str | None = None
    #: Entries to change; the others keep their current value.
    settings: dict[str, Any] | None = None
    is_public: bool | None = None


def _invalid(field: str, message: str, code: str = "invalid_settings") -> ValidationFailed:
    return ValidationFailed(
        message, code=code, details={"fields": [{"field": field, "message": message, "type": code}]}
    )


def _in_range(name: str, value: Decimal, low: str, high: str, *, low_open: bool = False) -> None:
    lo, hi = Decimal(low), Decimal(high)
    if value > hi or value < lo or (low_open and value == lo):
        bracket = "(" if low_open else "["
        raise _invalid(f"settings.{name}", f"{name} must be in {bracket}{low}, {high}].")


def validate_settings(raw: dict[str, Any] | None, *, kind: str, limits: Settings) -> AccountSettings:
    """Parse and check trading rules; raises ``ValidationFailed(code="invalid_settings")``."""
    raw = dict(raw or {})
    unknown = sorted(set(raw) - _SETTING_KEYS)
    if unknown:
        raise _invalid(f"settings.{unknown[0]}", f"Unknown setting {unknown[0][:40]!r}.")
    if raw.get("limit_fill") not in (None, "touch", "through"):
        raise _invalid("settings.limit_fill", "limit_fill must be 'touch' or 'through'.")
    commission = raw.get("commission")
    if commission is not None and not isinstance(commission, dict):
        raise _invalid("settings.commission", "commission must be an object.")
    for name in ("allow_fractional", "allow_short", "liquidity_guard"):
        if raw.get(name) is not None and not isinstance(raw[name], bool):
            raise _invalid(f"settings.{name}", f"{name} must be true or false.")
    raw.setdefault("max_open_orders", min(AccountSettings().max_open_orders, limits.max_open_orders_per_account))
    try:
        settings = AccountSettings.from_dict(raw)
    except (ValueError, TypeError, ArithmeticError, KeyError, AttributeError) as exc:
        raise _invalid("settings", "The settings contain a value that is not a number.") from exc

    model = settings.commission
    if model.kind not in _COMMISSION_KINDS:
        raise _invalid("settings.commission.kind", f"Commission kind must be one of {', '.join(_COMMISSION_KINDS)}.")
    _in_range("commission.rate", model.rate, "0", "0.05" if model.kind == "percent" else "1000")
    _in_range("commission.minimum", model.minimum, "0", "1000")
    if model.max_pct is not None:
        _in_range("commission.max_pct", model.max_pct, "0", "1", low_open=True)
    for name in ("slippage_bps", "crypto_slippage_bps", "spread_bps"):
        _in_range(name, getattr(settings, name), "0", "500")
    _in_range("initial_margin", settings.initial_margin, "0.1", "1")
    _in_range("maintenance_long", settings.maintenance_long, "0.05", "1")
    _in_range("maintenance_short", settings.maintenance_short, "0.05", "1")
    if settings.maintenance_long > settings.initial_margin:
        raise _invalid("settings.maintenance_long", "maintenance_long must not exceed initial_margin.")
    _in_range("margin_rate_apr", settings.margin_rate_apr, "0", "1")
    _in_range("borrow_rate_apr", settings.borrow_rate_apr, "0", "1")
    if settings.max_participation is not None:
        _in_range("max_participation", settings.max_participation, "0", "1", low_open=True)
    if not 1 <= settings.max_open_orders <= limits.max_open_orders_per_account:
        raise _invalid(
            "settings.max_open_orders",
            f"max_open_orders must be between 1 and {limits.max_open_orders_per_account}.",
        )
    if settings.allow_short and kind != "margin":
        raise _invalid("settings.allow_short", "Short selling needs a margin account.")
    return settings


def _clean_name(name: str) -> str:
    cleaned = " ".join(name.split())
    if not cleaned or len(cleaned) > _NAME_MAX:
        raise _invalid("name", f"The name must have 1 to {_NAME_MAX} characters.", "invalid_name")
    return cleaned


def checked_cash(value: Decimal | None, default: str) -> Decimal:
    try:
        amount = D(default) if value is None else D(value)
    except (ValueError, TypeError) as exc:
        raise _invalid("starting_cash", "The starting cash is not a number.", "invalid_amount") from exc
    if not MIN_STARTING_CASH <= amount <= MAX_STARTING_CASH or amount != money(amount):
        raise _invalid(
            "starting_cash",
            f"The starting cash must be between {MIN_STARTING_CASH} and {MAX_STARTING_CASH} in whole cents.",
            "invalid_amount",
        )
    return money(amount)


def _checked_amount(amount: Decimal) -> Decimal:
    if not amount.is_finite() or not 0 < amount <= MAX_STARTING_CASH or amount != money(amount):
        raise _invalid("amount", "The amount must be positive, in whole cents.", "invalid_amount")
    return money(amount)


def withdrawable(state: AccountState, valuation: Valuation) -> Decimal:
    """Cash that can leave the account without creating a loan or breaching initial margin."""
    if state.kind != "margin":
        return valuation.buying_power
    excess = (
        valuation.equity - valuation.initial_requirement - money(state.settings.initial_margin * valuation.reserved)
    )
    return max(ZERO, min(state.cash, excess))


async def open_books(session: AsyncSession, account: Account, view: WorldView) -> None:
    """Store a new account at the present of its world, holding nothing but its starting cash."""
    account.world_id = view.id
    account.currency = "USD"
    account.cash = account.net_deposits = account.starting_cash
    account.status = "active"
    account.last_bar_ts = None if view.last_session is None else day_start(view.last_session)
    session.add(account)
    await session.flush()
    await _base_entries(session, account, view.now, "deposit", "starting cash")


async def _base_entries(session: AsyncSession, account: Account, ts: datetime, kind: str, memo: str) -> None:
    """The first ledger row and the base snapshot against which the first return is measured."""
    session.add(
        CashTransaction(
            account_id=account.id,
            ts=ts,
            kind=kind,
            amount=account.starting_cash,
            balance_after=account.starting_cash,
            memo=memo,
        )
    )
    session.add(
        EquitySnapshot(
            account_id=account.id,
            ts=ts,
            kind=KIND_EOD,
            equity=float(account.starting_cash),
            cash=float(account.starting_cash),
        )
    )
    await session.flush()


class AccountService:
    def __init__(self, deps: SimDeps) -> None:
        self._deps = deps

    # ------------------------------------------------------------------ reading

    async def detail(self, user_id: int, account_id: int) -> AccountDetail:
        """The account with its engine valuation at the prices visible in its world."""
        return await one_account(self._deps, user_id, account_id)

    async def get(self, user_id: int, account_id: int) -> Account:
        """The account row alone (no prices are read)."""
        async with self._deps.db.read_session() as session:
            return await account_row(session, user_id, account_id)

    async def standstill(self, account_id: int) -> Standstill | None:
        """Why the account stands still at present, if it does (see :mod:`app.sim.price_kind`)."""
        async with self._deps.db.read_session() as session:
            kind = (await account_row(session, None, account_id)).price_kind
        return None if kind is None else standstill(kind, await self._deps.market_data.ready())

    async def require_trading(self, account_id: int, *, source: str = "user") -> None:
        """``Conflict(code="price_kind_mismatch")`` for an account that stands still, and
        ``Forbidden(code="competition_automation_not_allowed")`` where the rules of its competition do not let
        ``source`` trade."""
        async with self._deps.db.read_session() as session:
            competition_id = (await account_row(session, None, account_id)).competition_id
            competition = None if competition_id is None else await session.get(Competition, competition_id)
        if competition is not None and not automation_allowed(competition, source):
            raise automation_refused()
        still = await self.standstill(account_id)
        if still is not None:
            raise still.refusal()

    async def positions(self, user_id: int, account_id: int) -> list[PositionView]:
        return (await self.detail(user_id, account_id)).positions

    async def equity(self, user_id: int, account_id: int, *, range_: str = "all") -> list[EquitySnapshot]:
        """The equity curve: end-of-day snapshots, plus intraday ones for the short ranges."""
        if range_ not in EQUITY_RANGES:
            raise _invalid("range", f"range must be one of {', '.join(EQUITY_RANGES)}.", "invalid_range")
        context = await open_account(self._deps, user_id, account_id, with_marks=False)
        now = context.world.now
        days = EQUITY_RANGES[range_]
        start: datetime | None = None
        if range_ == "ytd":
            start = day_start(now.date().replace(month=1, day=1))
        elif days is not None:
            start = now - timedelta(days=days)
        kinds = (KIND_EOD, KIND_INTRADAY) if range_ in _INTRADAY_RANGES else (KIND_EOD,)
        async with self._deps.db.read_session() as session:
            return await snapshots.load_snapshots(
                session, account_id, kinds=kinds, start=start, limit=_MAX_CURVE_POINTS
            )

    async def flows_since(self, user_id: int, account_id: int, since: datetime) -> Flows | None:
        """What deposits and withdrawals after ``since`` did to the equity (see :func:`snapshots.flows_since`)."""
        async with self._deps.db.read_session() as session:
            await account_row(session, user_id, account_id)
            return await snapshots.flows_since(session, account_id, since)

    async def performance(self, user_id: int, account_id: int) -> PerformanceReport:
        """Time-weighted performance with the world's benchmark over the same snapshots."""
        context = await open_account(self._deps, user_id, account_id, with_marks=False)
        async with self._deps.db.read_session() as session:
            rows = await snapshots.load_snapshots(
                session, account_id, kinds=PERFORMANCE_KINDS, limit=_MAX_REPORT_SNAPSHOTS
            )
            fills = (
                await session.scalars(
                    select(Fill).where(Fill.account_id == account_id).order_by(Fill.id.desc()).limit(_MAX_REPORT_FILLS)
                )
            ).all()
            splits = await corporate.split_marks(session, account_id)
        market = context.market
        start = benchmark_bars = None
        if len(rows) >= 2 and context.still is None:  # there is no benchmark at the prices of the account then
            start = await account_start(market, context.account, rows[0].ts)
        if start is not None:
            benchmark_bars = await market.benchmark_total_return(start.session, rows[-1].ts.date())
        return snapshots.build_report(
            rows,
            list(reversed(fills)),
            splits=splits,
            benchmark_symbol=market.benchmark_symbol,
            benchmark_start=start,
            benchmark_bars=benchmark_bars,
            risk_free_rate=await market.risk_free_rate(),
            periods_per_year=365 if context.world.calendar == CALENDAR_24X7 else 252,
        )

    async def habits(self, user_id: int, account_id: int) -> Habits:
        """How the account trades, from its newest executions and its open positions at present prices."""
        detail = await self.detail(user_id, account_id)
        async with self._deps.db.read_session() as session:
            executions = await load_executions(session, account_id, _MAX_HABIT_FILLS)
            average = None
            if executions.fills:
                average = await session.scalar(
                    select(func.avg(EquitySnapshot.equity)).where(
                        EquitySnapshot.account_id == account_id,
                        EquitySnapshot.kind == KIND_EOD,
                        EquitySnapshot.ts >= executions.fills[0].ts,
                    )
                )
        equity = detail.valuation.equity
        return habits(
            executions,
            detail.positions,
            detail.settings,
            equity=equity,
            average_equity=float(equity) if average is None else average,
        )

    # ------------------------------------------------------------------ creating and changing

    async def create(self, user_id: int, data: AccountCreate) -> AccountDetail:
        deps = self._deps
        limits = deps.settings()
        name = _clean_name(data.name)
        if data.kind not in ("cash", "margin"):
            raise _invalid("kind", "The account kind must be 'cash' or 'margin'.", "invalid_kind")
        starting_cash = checked_cash(data.starting_cash, limits.default_starting_cash)
        settings = validate_settings(data.settings, kind=data.kind, limits=limits)
        benchmark = await self._benchmark_now(data.world_id)

        async with contextlib.AsyncExitStack() as stack:
            if data.world_id != LIVE_WORLD_ID:
                # A replay world must not move while an account is opened at its present.
                await stack.enter_async_context(deps.guard.clock(data.world_id))
            session = await stack.enter_async_context(deps.db.write_session())
            view = await world_view(deps, session, data.world_id)
            if view.is_replay and view.owner_user_id != user_id:
                await authorize_world(session, user_id, view.id)  # a world of somebody else does not exist
                raise Forbidden("Only the owner of a replay world opens accounts in it.", code="not_world_owner")
            if view.finished:
                raise Conflict("This world has finished.", code="world_finished")
            if data.is_public and not view.is_live:
                raise _invalid("is_public", "Only accounts in the live world can be public.", "invalid_visibility")
            active = await session.scalar(
                select(func.count())
                .select_from(Account)
                .where(
                    Account.user_id == user_id,
                    Account.status == "active",
                    Account.competition_id.is_(None),
                    Account.id.not_in(hidden_accounts()),
                )
            )
            if (active or 0) >= limits.max_accounts_per_user:
                raise Conflict(
                    f"At most {limits.max_accounts_per_user} active accounts are allowed.",
                    code="account_limit_reached",
                )
            rules = settings.to_dict()
            if data.is_public:
                check_equity(starting_cash, field="starting_cash")
                rules = with_new_record({**rules, "liquidity_guard": True}, 0)
            account = Account(
                user_id=user_id,
                name=name,
                kind=data.kind,
                starting_cash=starting_cash,
                settings={**rules, **benchmark},
                is_public=data.is_public,
            )
            await open_books(session, account, view)
        deps.bus.publish(account_event(user_id, account.id))
        return await self.detail(user_id, account.id)

    async def _benchmark_now(self, world_id: int) -> dict[str, Any]:
        """Where the benchmark stands while an account begins, for its settings. The snapshots of a replay account tell
        the same. Without a price at hand the comparison begins with the last close (:func:`account_start`)."""
        if world_id != LIVE_WORLD_ID:
            return {}
        async with self._deps.db.read_session() as session:
            view = await world_view(self._deps, session, world_id)
        try:
            async with asyncio.timeout(_BENCHMARK_PATIENCE):
                mark = await mark_at(market_for(self._deps, view, at_once=True), view.now, start=True)
        except (TimeoutError, AppError):
            return {}
        return {BENCHMARK_START_KEY: mark.to_dict()} if mark is not None and mark.certain else {}

    async def update(self, user_id: int, account_id: int, data: AccountUpdate) -> AccountDetail:
        deps = self._deps

        async def prepare(context: AccountContext) -> None:
            if data.is_public and not context.account.is_public and context.world.is_live:
                await context.read_volumes(context.symbols)

        async with (
            mutation(deps, user_id, account_id, prepare=prepare) as context,
            deps.db.write_session() as session,
        ):
            account = await account_row(session, user_id, account_id)
            if data.name is not None:
                account.name = _clean_name(data.name)
            public = account.is_public if data.is_public is None else data.is_public
            if data.is_public is not None:
                if public and not context.world.is_live:
                    raise _invalid("is_public", "Only accounts in the live world can be public.", "invalid_visibility")
                if account.competition_id is not None:
                    raise Forbidden("A competition account cannot change its visibility.", code="competition_account")
            if data.settings is not None or data.is_public is not None:
                if data.settings is not None and account.competition_id is not None:
                    raise Forbidden("The rules of a competition account are fixed.", code="competition_account")
                current = account_settings(account.settings).to_dict()
                merged = {**current, **(data.settings or {})}
                rules = validate_settings(merged, kind=account.kind, limits=deps.settings()).to_dict()
                if public:
                    rules["liquidity_guard"] = True
                rules |= {key: value for key, value in account.settings.items() if key in SERVICE_KEYS}
                if public and not account.is_public:  # or only the best of many accounts would be shown, afterwards
                    await self._check_publication(session, context)
                    rules = with_new_record(
                        rules, records_of(account.settings, account.is_public), since=context.world.now
                    )
                account.is_public = public
                account.settings = rules
            account.version += 1
        deps.bus.publish(account_event(user_id, account_id))
        return await self.detail(user_id, account_id)

    async def _check_publication(self, session: AsyncSession, context: AccountContext) -> None:
        loaded = await load_state(session, context.account.id)
        if not loaded.active:
            raise Conflict("The account is closed.", code="account_closed")
        check_equity(book.valuation(loaded.state, context.marks).equity, field="is_public")
        mode, now = self._deps.market_data.mode, context.world.now
        check_books(loaded, context.quoted, context.made, context.volumes, mode, now)

    # ------------------------------------------------------------------ cash

    async def _move_cash(self, user_id: int, account_id: int, amount: Decimal, kind: str, memo: str) -> Persisted:
        deps = self._deps
        amount = _checked_amount(amount)
        async with mutation(deps, user_id, account_id) as context, deps.db.write_session() as session:
            loaded = await load_state(session, account_id, user_id=user_id)
            if not loaded.active:
                raise Conflict("The account is closed.", code="account_closed")
            if loaded.account.competition_id is not None:
                raise Forbidden("A competition account cannot be funded.", code="competition_account")
            if loaded.account.is_public:
                raise Conflict(
                    "Money cannot be paid in or out while the account is on the public leaderboard. Take it off the"
                    " leaderboard first; its record starts over when you put it back.",
                    code="public_account",
                )
            state = loaded.state
            if kind == "withdrawal":
                available = withdrawable(state, book.valuation(state, context.marks))
                if amount > available:
                    raise ValidationFailed(
                        "The amount exceeds the cash that can be withdrawn.",
                        code="insufficient_funds",
                        details={"available": str(available)},
                    )
            elif state.cash + amount > MAX_STARTING_CASH:
                raise _invalid("amount", "The balance would exceed the maximum.", "invalid_amount")
            effects = Effects()
            signed = amount if kind == "deposit" else -amount
            book.adjust_cash(state, signed, kind, context.world.now, effects, memo[:_MEMO_MAX])
            if state.margin_call_since_ts is not None:  # a deposit may end the margin call at once
                book.evaluate_margin(
                    state, loaded.instruments, context.marks, context.world.now, effects, liquidate=False
                )
            persisted = await persist(session, loaded, effects)
            valuation = book.valuation(state, context.marks, exact=True)
            await snapshots.record_flow(
                session,
                loaded.account,
                valuation,
                signed,
                context.world.now,
                shares=loaded.value_of_shares(context.marks),
                made={symbol: context.made[symbol] for symbol in loaded.shares if symbol in context.made},
            )
        await announce(deps, persisted)
        return persisted

    async def deposit(self, user_id: int, account_id: int, amount: Decimal, memo: str = "") -> AccountDetail:
        """Add virtual cash (a ``deposit`` ledger row; neutral for time-weighted performance)."""
        await self._move_cash(user_id, account_id, amount, "deposit", memo)
        return await self.detail(user_id, account_id)

    async def withdraw(self, user_id: int, account_id: int, amount: Decimal, memo: str = "") -> AccountDetail:
        """Remove virtual cash that is neither reserved by working orders nor needed as margin."""
        await self._move_cash(user_id, account_id, amount, "withdrawal", memo)
        return await self.detail(user_id, account_id)

    # ------------------------------------------------------------------ reset and close

    async def reset(self, user_id: int, account_id: int, *, starting_cash: Decimal | None = None) -> AccountDetail:
        """Start over: orders, fills, positions, ledger and snapshots are erased and the reset is counted. The next
        order binds the account to the kind of prices of its time."""
        deps = self._deps
        world_id = (await self.get(user_id, account_id)).world_id
        benchmark = await self._benchmark_now(world_id)
        async with (
            mutation(deps, user_id, account_id, while_still=True) as context,
            deps.db.write_session() as session,
        ):
            account = await account_row(session, user_id, account_id)
            if account.status != "active":
                raise Conflict("The account is closed.", code="account_closed")
            if account.competition_id is not None:
                raise Forbidden("A competition account cannot be reset.", code="competition_account")
            if starting_cash is not None:
                account.starting_cash = checked_cash(starting_cash, deps.settings().default_starting_cash)
            if account.is_public:
                check_equity(account.starting_cash, field="starting_cash")
            await session.execute(delete(OrderRow).where(OrderRow.account_id == account_id))
            await session.execute(delete(Position).where(Position.account_id == account_id))
            await session.execute(delete(CashTransaction).where(CashTransaction.account_id == account_id))
            await snapshots.delete_snapshots(session, account_id)
            account.price_kind = None
            forgotten = SERVICE_KEYS - {AUTOMATION_KEY, RECORDS_KEY}
            kept = {key: value for key, value in account.settings.items() if key not in forgotten}
            if account.is_public:
                kept = with_new_record(kept, records_of(account.settings, account.is_public))
            account.settings = {**kept, **benchmark}
            account.cash = account.starting_cash
            account.net_deposits = account.starting_cash
            account.realized_pnl = account.fees_paid = account.dividends = account.financing = Decimal("0.00")
            account.margin_call_since_ts = None
            account.reset_count += 1
            account.version += 1
            view = context.world
            account.last_bar_ts = None if view.last_session is None else day_start(view.last_session)
            await _base_entries(session, account, view.now, "reset", "account reset")
        deps.bus.publish(account_event(user_id, account_id))
        return await self.detail(user_id, account_id)

    async def close(self, user_id: int, account_id: int) -> AccountDetail:
        """Close the account: open orders are cancelled, the books are frozen and it stops counting
        against the account limit. An account that an automation trades must be released first."""
        deps = self._deps
        async with (
            mutation(deps, user_id, account_id, while_still=True) as context,
            deps.db.write_session() as session,
        ):
            loaded = await load_state(session, account_id, user_id=user_id)
            account = loaded.account
            if automation_claim(account.settings) is not None:
                raise Conflict("Stop the automation on this account first.", code="automation_active")
            if account.competition_id is not None:
                raise Forbidden("A competition account cannot be closed.", code="competition_account")
            effects = Effects()
            if loaded.active:
                book.cancel_all(loaded.state, context.world.now, effects, reason="account_closed")
                account.status = "closed"
                account.is_public = False
                effects.account_changed = True
            persisted = await persist(session, loaded, effects)
        await announce(deps, persisted)
        return await self.detail(user_id, account_id)

    # ------------------------------------------------------------------ listing
    # Defined last: inside the class body the name ``list`` then still means the built-in type.

    async def list(
        self, user_id: int, *, world_id: int | None = None, include_closed: bool = False
    ) -> list[AccountDetail]:
        return await user_accounts(self._deps, user_id, world_id=world_id, include_closed=include_closed)

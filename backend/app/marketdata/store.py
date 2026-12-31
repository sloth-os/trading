"""Repository for the shared market tables.

Everything the market data service persists goes through :class:`MarketStore`: instruments, daily bars
with their coverage bookkeeping, corporate actions, the last quote per instrument, headlines,
fundamentals and provider health. The methods take and return the value types of
``app.marketdata.types`` (never ORM rows), open their own short transaction and perform no other I/O,
so callers can fetch from the network first and store afterwards.

SQLite and PostgreSQL are both supported; the only dialect-specific construct, ``INSERT … ON CONFLICT``,
is built by :func:`upsert_statement`.
"""

from __future__ import annotations

import contextlib
from collections import Counter
from collections.abc import AsyncIterator, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, tzinfo
from typing import Any, Final

import numpy as np
from sqlalchemy import and_, delete, func, not_, or_, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.dml import Insert

from app.core.clock import day_start
from app.db.base import Base
from app.db.models.market import (
    Bar,
    BarSeries,
    CorporateAction,
    Fundamentals,
    Instrument,
    NewsItem,
    ProviderState,
    QuoteSnapshot,
)
from app.db.session import Database
from app.db.types import code_point_order
from app.marketdata.synthetic import catalogue
from app.marketdata.types import (
    TIMEFRAME_DAILY,
    ActionData,
    BarData,
    InstrumentRef,
    NewsData,
    QuoteData,
)

#: Exchange code of rows the service keeps for its own bookkeeping; they never show up in a search.
INTERNAL_EXCHANGE: Final = "INTERNAL"
SYNTHETIC_SOURCE: Final = "synthetic"
#: ``carried_from`` of a split that was in the bars as long as there have been any.
ALWAYS: Final = datetime(1970, 1, 1, tzinfo=UTC)

_BAR_CHUNK: Final = 1000
_ROW_CHUNK: Final = 500
_IN_CHUNK: Final = 500
_INSTRUMENT_FIELDS: Final = frozenset(
    {
        "name",
        "exchange",
        "asset_class",
        "currency",
        "timezone",
        "calendar",
        "tradable",
        "shortable",
        "fractionable",
        "provider_symbols",
        "meta",
    }
)


#: Lengths of the columns whose text comes from a source and is only shown.
_SHOWN_LENGTHS: Final = {"name": 200, "exchange": 32}


class _Unset:
    """Marks an argument that was not given (``None`` is a real value for coverage fields)."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "UNSET"


UNSET: Final = _Unset()


@dataclass(frozen=True, slots=True)
class NewInstrument:
    """Reference data of an instrument that is about to be stored."""

    symbol: str
    name: str = ""
    exchange: str = ""
    asset_class: str = "equity"
    currency: str = "USD"
    timezone: str = "America/New_York"
    calendar: str = "XNYS"
    tradable: bool = True
    shortable: bool = True
    fractionable: bool = True
    provider_symbols: dict[str, Any] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SeriesCoverage:
    """What the bar cache holds for one instrument and timeframe.

    ``coverage_start`` is the earliest date that was requested upstream (the first stored bar may be
    later when the source has less history), ``coverage_end`` the date of the last stored bar.
    """

    instrument_id: int
    timeframe: str = TIMEFRAME_DAILY
    source: str = ""
    coverage_start: date | None = None
    coverage_end: date | None = None
    refreshed_at: datetime | None = None
    actions_checked_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class FundamentalsRecord:
    payload: dict[str, Any]
    source: str
    fetched_at: datetime
    as_of: datetime | None = None


@dataclass(frozen=True, slots=True)
class ProviderStateRecord:
    provider: str
    ok_count: int = 0
    error_count: int = 0
    last_ok_at: datetime | None = None
    last_error_at: datetime | None = None
    last_error: str = ""
    cooldown_until: datetime | None = None


def upsert_statement(
    dialect: str, model: type[Base], conflict: Sequence[str], update: Sequence[str] = (), *, known: Sequence[str] = ()
) -> Insert:
    """``INSERT … ON CONFLICT (conflict) DO UPDATE SET update = excluded.update`` for the dialect
    (``DO NOTHING`` when ``update`` is empty). The columns ``known`` are changed only by values that are not null.
    Execute it with a list of row dictionaries."""
    statement: sqlite.Insert | postgresql.Insert
    if dialect == "sqlite":
        statement = sqlite.insert(model)
    elif dialect == "postgresql":
        statement = postgresql.insert(model)
    else:
        raise ValueError(f"unsupported database dialect {dialect!r}")
    if not update:
        return statement.on_conflict_do_nothing(index_elements=list(conflict))
    changes: dict[str, Any] = {name: statement.excluded[name] for name in update}
    changes |= {name: func.coalesce(statement.excluded[name], getattr(model, name)) for name in known}
    return statement.on_conflict_do_update(index_elements=list(conflict), set_=changes)


def _chunks[T](items: Sequence[T], size: int) -> Iterator[Sequence[T]]:
    for offset in range(0, len(items), size):
        yield items[offset : offset + size]


def _to_day(value: datetime | None) -> date | None:
    return None if value is None else value.astimezone(UTC).date()


def _to_instant(value: date | None) -> datetime | None:
    return None if value is None else day_start(value)


def _ref(row: Instrument) -> InstrumentRef:
    return InstrumentRef(
        id=row.id,
        symbol=row.symbol,
        name=row.name,
        exchange=row.exchange,
        asset_class=row.asset_class,
        currency=row.currency,
        timezone=row.timezone,
        calendar=row.calendar,
        tradable=row.tradable,
        shortable=row.shortable,
        fractionable=row.fractionable,
        meta=dict(row.meta or {}),
    )


def _coverage(row: BarSeries) -> SeriesCoverage:
    return SeriesCoverage(
        instrument_id=row.instrument_id,
        timeframe=row.timeframe,
        source=row.source,
        coverage_start=_to_day(row.coverage_start),
        coverage_end=_to_day(row.coverage_end),
        refreshed_at=row.refreshed_at,
        actions_checked_at=row.actions_checked_at,
    )


def _bar_rows(instrument_id: int, bars: BarData) -> list[dict[str, Any]]:
    return [
        {
            "instrument_id": instrument_id,
            "timeframe": bars.timeframe,
            "ts": datetime.fromtimestamp(int(bars.ts[i]), tz=UTC),
            "open": float(bars.open[i]),
            "high": float(bars.high[i]),
            "low": float(bars.low[i]),
            "close": float(bars.close[i]),
            "volume": float(bars.volume[i]),
        }
        for i in range(len(bars))
    ]


def _action_rows(instrument_id: int, actions: Iterable[ActionData]) -> list[dict[str, Any]]:
    unique = {(action.ex_date, action.kind): action for action in actions}
    return [
        {
            "instrument_id": instrument_id,
            "ex_date": action.ex_date,
            "kind": action.kind,
            "value": float(action.value),
            "source": action.source[:32],
            "carried_from": action.carried_from,
        }
        for action in unique.values()
    ]


def _action(symbol: str, row: CorporateAction) -> ActionData:
    return ActionData(
        symbol=symbol,
        ex_date=row.ex_date,
        kind=row.kind,
        value=row.value,
        source=row.source,
        carried_from=row.carried_from,
    )


class MarketStore:
    """Reads and writes of the market tables. Every method is one short unit of work."""

    def __init__(self, db: Database) -> None:
        self._db = db
        self._dialect = "sqlite" if db.is_sqlite else "postgresql"
        #: By instrument, what :meth:`read_series` tells besides the bars, as long as nobody changes any of it, and how
        #: many changes have begun and ended.
        self._headers: dict[int, tuple[SeriesCoverage, list[ActionData]]] = {}
        self._begun: Counter[int] = Counter()
        self._ended: Counter[int] = Counter()

    @contextlib.asynccontextmanager
    async def _rewriting(self, instrument_id: int) -> AsyncIterator[AsyncSession]:
        """The transaction of whoever changes the bars of an instrument, what they are as of, or its splits."""
        self._begun[instrument_id] += 1
        self._headers.pop(instrument_id, None)
        try:
            async with self._db.write_session() as session:
                yield session
        finally:
            self._ended[instrument_id] += 1

    def _upsert(
        self, model: type[Base], conflict: Sequence[str], update: Sequence[str] = (), *, known: Sequence[str] = ()
    ) -> Insert:
        return upsert_statement(self._dialect, model, conflict, update, known=known)

    # ------------------------------------------------------------------ instruments

    async def get_instrument(self, symbol: str) -> InstrumentRef | None:
        async with self._db.read_session() as session:
            row = (await session.execute(select(Instrument).where(Instrument.symbol == symbol))).scalar_one_or_none()
            return None if row is None else _ref(row)

    async def get_instruments(self, symbols: Iterable[str]) -> dict[str, InstrumentRef]:
        wanted = sorted(set(symbols))
        found: dict[str, InstrumentRef] = {}
        async with self._db.read_session() as session:
            for chunk in _chunks(wanted, _IN_CHUNK):
                rows = (await session.execute(select(Instrument).where(Instrument.symbol.in_(chunk)))).scalars()
                found.update((row.symbol, _ref(row)) for row in rows)
        return found

    async def instruments_by_id(self, ids: Iterable[int]) -> dict[int, InstrumentRef]:
        wanted = sorted(set(ids))
        found: dict[int, InstrumentRef] = {}
        async with self._db.read_session() as session:
            for chunk in _chunks(wanted, _IN_CHUNK):
                rows = (await session.execute(select(Instrument).where(Instrument.id.in_(chunk)))).scalars()
                found.update((row.id, _ref(row)) for row in rows)
        return found

    async def count_instruments(self) -> int:
        async with self._db.read_session() as session:
            return int((await session.execute(select(func.count()).select_from(Instrument))).scalar_one())

    @staticmethod
    def _instrument_row(new: NewInstrument) -> dict[str, Any]:
        return {
            "symbol": new.symbol,
            "name": new.name[: _SHOWN_LENGTHS["name"]],
            "exchange": new.exchange[: _SHOWN_LENGTHS["exchange"]],
            "asset_class": new.asset_class,
            "currency": new.currency[:8],
            "timezone": new.timezone,
            "calendar": new.calendar,
            "tradable": new.tradable,
            "shortable": new.shortable,
            "fractionable": new.fractionable,
            "provider_symbols": dict(new.provider_symbols),
            "meta": dict(new.meta),
        }

    async def create_instrument(self, new: NewInstrument) -> InstrumentRef:
        """Stores the instrument unless its symbol exists already; returns the stored row either way."""
        async with self._db.write_session() as session:
            await session.execute(self._upsert(Instrument, ["symbol"]), [self._instrument_row(new)])
            row = (await session.execute(select(Instrument).where(Instrument.symbol == new.symbol))).scalar_one()
            return _ref(row)

    async def create_instruments(self, rows: Sequence[NewInstrument]) -> None:
        """Bulk variant of :meth:`create_instrument` (existing symbols are left untouched)."""
        unique = list({new.symbol: new for new in rows}.values())
        for chunk in _chunks(unique, _ROW_CHUNK):
            async with self._db.write_session() as session:
                await session.execute(
                    self._upsert(Instrument, ["symbol"]), [self._instrument_row(new) for new in chunk]
                )

    async def update_instrument(self, instrument_id: int, changes: Mapping[str, Any]) -> InstrumentRef | None:
        """Changes reference data of an instrument; ``None`` when it does not exist."""
        unknown = set(changes) - _INSTRUMENT_FIELDS
        if unknown:
            raise ValueError(f"not an updatable instrument field: {sorted(unknown)}")
        async with self._db.write_session() as session:
            row = await session.get(Instrument, instrument_id)
            if row is None:
                return None
            for name, value in changes.items():
                setattr(row, name, value[: _SHOWN_LENGTHS[name]] if name in _SHOWN_LENGTHS else value)
            await session.flush()
            return _ref(row)

    async def name_stand_ins(self, label: str) -> None:
        """Names the rows that the generator created for real symbols by their symbol, followed by ``label``."""
        named = Instrument.symbol + label
        async with self._db.write_session() as session:
            await session.execute(
                update(Instrument)
                .where(
                    Instrument.meta["source"].as_string() == SYNTHETIC_SOURCE,
                    Instrument.asset_class != "synthetic",
                    Instrument.name != named,
                )
                .values(name=named)
                .execution_options(synchronize_session=False)
            )

    async def search_instruments(
        self, query: str, *, spelling: str | None = None, limit: int = 12
    ) -> list[InstrumentRef]:
        """Stored instruments matching by symbol (exact, then prefix), then by name. ``spelling`` is the canonical
        form of the query, when it has one: ``BRK.B`` for ``brk-b``.

        A row that the generator made for a symbol outside its catalogue is left out, whoever caused it: it has
        prices for any text, so the row may be the beginning of a symbol that somebody was typing.
        """
        needle = " ".join(query.split())
        if not needle or limit <= 0:
            return []
        generated = or_(
            Instrument.asset_class == "synthetic",
            Instrument.meta["source"].as_string().is_not_distinct_from(SYNTHETIC_SOURCE),
        )
        visible = and_(
            Instrument.exchange != INTERNAL_EXCHANGE, or_(Instrument.symbol.in_(catalogue()), not_(generated))
        )
        by_text = Instrument.symbol.startswith(needle.upper(), autoescape=True)
        async with self._db.read_session() as session:
            by_symbol = (
                await session.execute(
                    select(Instrument)
                    .where(visible, by_text if spelling is None else or_(by_text, Instrument.symbol == spelling))
                    .order_by(func.length(Instrument.symbol), code_point_order(Instrument.symbol))
                    .limit(limit)
                )
            ).scalars()
            found = {row.symbol: _ref(row) for row in by_symbol}
            if len(found) < limit and len(needle) >= 2:
                by_name = (
                    await session.execute(
                        select(Instrument)
                        .where(visible, Instrument.name.icontains(needle, autoescape=True))
                        .order_by(code_point_order(Instrument.symbol))
                        .limit(limit)
                    )
                ).scalars()
                for row in by_name:
                    found.setdefault(row.symbol, _ref(row))
        return list(found.values())[:limit]

    # ------------------------------------------------------------------ bars and coverage

    async def upsert_bars(self, instrument_id: int, bars: BarData) -> int:
        """Inserts or overwrites bars, one short transaction per chunk. Returns the number of rows."""
        rows = _bar_rows(instrument_id, bars)
        statement = self._upsert(Bar, ["instrument_id", "timeframe", "ts"], ["open", "high", "low", "close", "volume"])
        for chunk in _chunks(rows, _BAR_CHUNK):
            async with self._rewriting(instrument_id) as session:
                await session.execute(statement, list(chunk))
        return len(rows)

    async def replace_series(
        self,
        coverage: SeriesCoverage,
        bars: BarData,
        *,
        actions: Sequence[ActionData] = (),
        now: datetime | None = None,
        tz: tzinfo = UTC,
    ) -> None:
        """Atomically replaces the stored series of ``coverage.instrument_id`` with ``bars``, writes the coverage row as
        given and records ``actions``: the splits that made the download necessary, because the present bars lack them.
        Readers see either the old or the new series, never a mixture.

        The bars that are given out carry those of them from ``now`` on that they have not been adjusted for when they
        were read: a split that nobody knew, or that they were thought to carry. Ex-dates begin at midnight in ``tz``."""
        if bars.timeframe != coverage.timeframe:
            raise ValueError("bars and coverage have different timeframes")
        rows = _bar_rows(coverage.instrument_id, bars)
        statement = self._upsert(Bar, ["instrument_id", "timeframe", "ts"], ["open", "high", "low", "close", "volume"])
        async with self._rewriting(coverage.instrument_id) as session:
            if actions and now is not None:
                actions = await self._carried_from_now(session, coverage.instrument_id, actions, now, tz)
            await session.execute(
                delete(Bar).where(Bar.instrument_id == coverage.instrument_id, Bar.timeframe == coverage.timeframe)
            )
            for chunk in _chunks(rows, _BAR_CHUNK):
                await session.execute(statement, list(chunk))
            await self._write_coverage(session, coverage)
            await self._write_actions(session, coverage.instrument_id, actions)

    @staticmethod
    async def _carried_from_now(
        session: AsyncSession, instrument_id: int, splits: Sequence[ActionData], now: datetime, tz: tzinfo
    ) -> list[ActionData]:
        refreshed_at = await session.scalar(
            select(BarSeries.refreshed_at).where(
                BarSeries.instrument_id == instrument_id, BarSeries.timeframe == TIMEFRAME_DAILY
            )
        )
        query = select(CorporateAction.ex_date).where(
            CorporateAction.instrument_id == instrument_id, CorporateAction.kind == "split"
        )
        known, today = set(await session.scalars(query)), now.astimezone(tz).date()
        presumed = date.min if refreshed_at is None else refreshed_at.astimezone(tz).date()
        return [
            replace(split, carried_from=now)
            if split.ex_date <= today and (split.ex_date not in known or split.ex_date <= presumed)
            else split
            for split in splits
        ]

    async def read_bars(
        self,
        instrument_id: int,
        symbol: str,
        *,
        timeframe: str = TIMEFRAME_DAILY,
        start: date | None = None,
        end: date | None = None,
        limit: int | None = None,
        source: str = "",
    ) -> BarData:
        """Stored bars keyed in ``[start, end]`` ascending; with ``limit`` the last ``limit`` of them."""
        async with self._db.read_session() as session:
            return await self._bars(session, instrument_id, symbol, timeframe, start, end, limit, source)

    @staticmethod
    async def _bars(
        session: AsyncSession,
        instrument_id: int,
        symbol: str,
        timeframe: str,
        start: date | None,
        end: date | None,
        limit: int | None,
        source: str,
    ) -> BarData:
        query = select(Bar.ts, Bar.open, Bar.high, Bar.low, Bar.close, Bar.volume).where(
            Bar.instrument_id == instrument_id, Bar.timeframe == timeframe
        )
        if start is not None:
            query = query.where(Bar.ts >= day_start(start))
        if end is not None:
            query = query.where(Bar.ts <= day_start(end))
        if limit is not None:
            if limit <= 0:
                return BarData(symbol=symbol, timeframe=timeframe, source=source)
            query = query.order_by(Bar.ts.desc()).limit(limit)
        else:
            query = query.order_by(Bar.ts)
        rows = (await session.execute(query)).all()
        if not rows:
            return BarData(symbol=symbol, timeframe=timeframe, source=source)
        if limit is not None:
            rows = rows[::-1]
        values = np.asarray([row[1:6] for row in rows], dtype=np.float64)
        return BarData(
            symbol=symbol,
            timeframe=timeframe,
            ts=np.asarray([int(row[0].timestamp()) for row in rows], dtype=np.int64),
            open=values[:, 0].copy(),
            high=values[:, 1].copy(),
            low=values[:, 2].copy(),
            close=values[:, 3].copy(),
            volume=values[:, 4].copy(),
            source=source,
        )

    async def read_series(
        self,
        instrument_id: int,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        limit: int | None = None,
    ) -> tuple[SeriesCoverage | None, BarData, list[ActionData]]:
        """What the daily bars are as of, the bars of :meth:`read_bars`, and the real splits of the instrument in their
        order: all three as of one moment."""
        header = self._headers.get(instrument_id)
        if header is not None:
            bars = await self.read_bars(
                instrument_id, symbol, start=start, end=end, limit=limit, source=header[0].source
            )
            if self._headers.get(instrument_id) is header:  # nobody has begun to change them meanwhile
                return header[0], bars, header[1]
        begun = self._begun[instrument_id]
        quiet = begun == self._ended[instrument_id]
        splits = select(CorporateAction).where(
            CorporateAction.instrument_id == instrument_id,
            CorporateAction.kind == "split",
            CorporateAction.source != SYNTHETIC_SOURCE,
        )
        async with self._db.read_session() as session:
            row = await session.get(BarSeries, (instrument_id, TIMEFRAME_DAILY))
            if row is None:
                return None, BarData(symbol=symbol), []
            bars = await self._bars(session, instrument_id, symbol, TIMEFRAME_DAILY, start, end, limit, row.source)
            found = await session.scalars(splits.order_by(CorporateAction.ex_date))
            header = (_coverage(row), [_action(symbol, split) for split in found])
        if quiet and begun == self._begun[instrument_id]:
            self._headers[instrument_id] = header
        return header[0], bars, header[1]

    async def delete_bars(self, instrument_id: int, timeframe: str = TIMEFRAME_DAILY) -> int:
        """Drops the stored series and its coverage row (before a re-download). Returns the bar count."""
        async with self._rewriting(instrument_id) as session:
            result = await session.execute(
                delete(Bar).where(Bar.instrument_id == instrument_id, Bar.timeframe == timeframe)
            )
            await session.execute(
                delete(BarSeries).where(BarSeries.instrument_id == instrument_id, BarSeries.timeframe == timeframe)
            )
            return int(getattr(result, "rowcount", 0) or 0)

    async def get_series(self, instrument_id: int, timeframe: str = TIMEFRAME_DAILY) -> SeriesCoverage | None:
        async with self._db.read_session() as session:
            row = await session.get(BarSeries, (instrument_id, timeframe))
            return None if row is None else _coverage(row)

    async def set_series(
        self,
        instrument_id: int,
        timeframe: str = TIMEFRAME_DAILY,
        *,
        source: str | _Unset = UNSET,
        coverage_start: date | _Unset | None = UNSET,
        coverage_end: date | _Unset | None = UNSET,
        refreshed_at: datetime | _Unset | None = UNSET,
        actions_checked_at: datetime | _Unset | None = UNSET,
    ) -> SeriesCoverage:
        """Creates the coverage row if necessary and changes the given fields only."""
        async with self._rewriting(instrument_id) as session:
            row = await session.get(BarSeries, (instrument_id, timeframe))
            if row is None:
                row = BarSeries(instrument_id=instrument_id, timeframe=timeframe, source="")
                session.add(row)
            if not isinstance(source, _Unset):
                row.source = source[:32]
            if not isinstance(coverage_start, _Unset):
                row.coverage_start = _to_instant(coverage_start)
            if not isinstance(coverage_end, _Unset):
                row.coverage_end = _to_instant(coverage_end)
            if not isinstance(refreshed_at, _Unset):
                row.refreshed_at = refreshed_at
            if not isinstance(actions_checked_at, _Unset):
                row.actions_checked_at = actions_checked_at
            await session.flush()
            return _coverage(row)

    async def redate_series(
        self,
        instrument_id: int,
        *,
        seen: datetime,
        refreshed_at: datetime,
        now: datetime,
        tz: tzinfo,
        ratio: float = 1.0,
    ) -> SeriesCoverage | None:
        """Changes the time that the daily bars are as of, unless they have been refreshed again since ``seen``. Of
        bars that were adjusted for a split too early, ``ratio`` takes it back: new shares per share that they are of.

        When the time turns out to be an earlier one, the splits in between were thought to be in the bars. They are
        adjusted for them only from ``now`` on. Ex-dates begin at midnight in ``tz``."""
        async with self._rewriting(instrument_id) as session:
            row = await session.get(BarSeries, (instrument_id, TIMEFRAME_DAILY))
            if row is None or row.refreshed_at != seen:
                return None
            if ratio != 1.0:
                await self._count_in_old_shares(session, instrument_id, ratio)
            row.refreshed_at = refreshed_at
            carried, presumed = refreshed_at.astimezone(tz).date(), seen.astimezone(tz).date()
            missing = (
                CorporateAction.instrument_id == instrument_id,
                CorporateAction.kind == "split",
                CorporateAction.source != SYNTHETIC_SOURCE,
                CorporateAction.ex_date > carried,
                CorporateAction.ex_date <= presumed,
            )
            await session.execute(update(CorporateAction).where(*missing).values(carried_from=now))
            await session.flush()
            return _coverage(row)

    @staticmethod
    async def _count_in_old_shares(
        session: AsyncSession, instrument_id: int, ratio: float, *, before: date | None = None
    ) -> None:
        """Puts the daily bars, or those before a day, on the basis of a share that has been split into ``ratio`` ones."""
        prices = {name: getattr(Bar, name) * ratio for name in ("open", "high", "low", "close")}
        bars = [Bar.instrument_id == instrument_id, Bar.timeframe == TIMEFRAME_DAILY]
        if before is not None:
            bars.append(Bar.ts < day_start(before))
        await session.execute(update(Bar).where(*bars).values(**prices, volume=Bar.volume / ratio))

    async def _write_coverage(self, session: AsyncSession, coverage: SeriesCoverage) -> None:
        statement = self._upsert(
            BarSeries,
            ["instrument_id", "timeframe"],
            ["source", "coverage_start", "coverage_end", "refreshed_at", "actions_checked_at"],
        )
        await session.execute(
            statement,
            [
                {
                    "instrument_id": coverage.instrument_id,
                    "timeframe": coverage.timeframe,
                    "source": coverage.source[:32],
                    "coverage_start": _to_instant(coverage.coverage_start),
                    "coverage_end": _to_instant(coverage.coverage_end),
                    "refreshed_at": coverage.refreshed_at,
                    "actions_checked_at": coverage.actions_checked_at,
                }
            ],
        )

    # ------------------------------------------------------------------ corporate actions

    async def _write_actions(self, session: AsyncSession, instrument_id: int, actions: Iterable[ActionData]) -> int:
        rows = _action_rows(instrument_id, actions)
        statement = self._upsert(
            CorporateAction, ["instrument_id", "ex_date", "kind"], ["value", "source"], known=["carried_from"]
        )
        for chunk in _chunks(rows, _ROW_CHUNK):
            await session.execute(statement, list(chunk))
        return len(rows)

    async def upsert_actions(self, instrument_id: int, actions: Iterable[ActionData]) -> int:
        """Stores actions keyed by (ex-date, kind); a known action gets the new value and source."""
        items = list(actions)
        if not items:
            return 0
        async with self._rewriting(instrument_id) as session:
            return await self._write_actions(session, instrument_id, items)

    async def add_splits(
        self,
        instrument_id: int,
        actions: Iterable[ActionData],
        late: Collection[date],
        *,
        as_traded: Collection[str],
        now: datetime,
        tz: tzinfo,
    ) -> None:
        """Stores ``actions`` as :meth:`upsert_actions` does, among them splits that nobody knew here when their
        ex-dates, those of ``late``, began. The bars that are given out carry them from this moment on: those that
        are as of an earlier day are adjusted when they are read, and those of sources that tell prices ``as_traded``,
        which were adjusted for the splits known so far, are adjusted now. Other bars have carried them all along, as
        well as those that are yet to come. Ex-dates begin at midnight in ``tz``."""
        noted: list[ActionData] = []
        async with self._rewriting(instrument_id) as session:
            row = await session.get(BarSeries, (instrument_id, TIMEFRAME_DAILY))
            as_of = None
            if row is not None and row.coverage_end is not None and row.source != SYNTHETIC_SOURCE:
                as_of = None if row.refreshed_at is None else row.refreshed_at.astimezone(tz).date()
            for action in actions:
                if action.kind == "split" and action.ex_date in late:
                    if row is None or as_of is None or (action.ex_date <= as_of and row.source not in as_traded):
                        action = replace(action, carried_from=ALWAYS)
                    else:
                        if action.ex_date <= as_of:
                            ratio = 1.0 / action.value
                            await self._count_in_old_shares(session, instrument_id, ratio, before=action.ex_date)
                        action = replace(action, carried_from=now)
                noted.append(action)
            await self._write_actions(session, instrument_id, noted)

    async def delete_actions(self, instrument_id: int, actions: Iterable[ActionData]) -> None:
        """Removes actions that will not happen."""
        async with self._rewriting(instrument_id) as session:
            for action in actions:
                await session.execute(
                    delete(CorporateAction).where(
                        CorporateAction.instrument_id == instrument_id,
                        CorporateAction.ex_date == action.ex_date,
                        CorporateAction.kind == action.kind,
                    )
                )

    async def read_actions(
        self,
        instrument_id: int,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        kinds: Sequence[str] = ("split", "dividend"),
        synthetic: bool | None = None,
    ) -> list[ActionData]:
        """Actions with ex-date in ``[start, end]`` ascending. ``synthetic`` restricts the result to
        generated (True) or real (False) records."""
        query = select(CorporateAction).where(
            CorporateAction.instrument_id == instrument_id, CorporateAction.kind.in_(list(kinds))
        )
        if start is not None:
            query = query.where(CorporateAction.ex_date >= start)
        if end is not None:
            query = query.where(CorporateAction.ex_date <= end)
        if synthetic is True:
            query = query.where(CorporateAction.source == SYNTHETIC_SOURCE)
        elif synthetic is False:
            query = query.where(CorporateAction.source != SYNTHETIC_SOURCE)
        async with self._db.read_session() as session:
            rows = (await session.execute(query.order_by(CorporateAction.ex_date, CorporateAction.kind))).scalars()
            return [_action(symbol, row) for row in rows]

    async def splits_between(self, start: date, end: date) -> list[ActionData]:
        """The real splits of all instruments with an ex-date in ``[start, end]``, ascending."""
        query = (
            select(Instrument.symbol, CorporateAction)
            .join(Instrument, Instrument.id == CorporateAction.instrument_id)
            .where(
                CorporateAction.ex_date.between(start, end),
                CorporateAction.kind == "split",
                CorporateAction.source != SYNTHETIC_SOURCE,
            )
            .order_by(CorporateAction.ex_date, Instrument.symbol)
        )
        async with self._db.read_session() as session:
            return [_action(symbol, row) for symbol, row in await session.execute(query)]

    # ------------------------------------------------------------------ quote snapshots

    async def upsert_quote_snapshots(self, quotes: Sequence[tuple[int, QuoteData]]) -> int:
        """Stores the latest quote per instrument id (batched)."""
        rows = [
            {
                "instrument_id": instrument_id,
                "ts": quote.ts,
                "price": float(quote.price),
                "bid": quote.bid,
                "ask": quote.ask,
                "open": quote.open,
                "high": quote.high,
                "low": quote.low,
                "prev_close": quote.prev_close,
                "volume": quote.volume,
                "market_state": quote.market_state[:16],
                "source": quote.source[:32],
                "fetched_at": quote.observed_at,
            }
            for instrument_id, quote in {instrument_id: quote for instrument_id, quote in quotes}.items()
        ]
        statement = self._upsert(
            QuoteSnapshot,
            ["instrument_id"],
            [name for name in rows[0] if name != "instrument_id"] if rows else [],
        )
        for chunk in _chunks(rows, _ROW_CHUNK):
            async with self._db.write_session() as session:
                await session.execute(statement, list(chunk))
        return len(rows)

    async def quoted_at(self, instrument_id: int) -> datetime | None:
        """When the latest stored price of the instrument was made."""
        async with self._db.read_session() as session:
            snapshot = await session.get(QuoteSnapshot, instrument_id)
            return None if snapshot is None else snapshot.ts

    async def read_quote_snapshots(self, *, limit: int = 5000) -> list[QuoteData]:
        """The most recently fetched snapshots (used to warm the in-memory cache at start-up).
        ``delayed`` is not stored; the caller restores it from the source."""
        query = (
            select(QuoteSnapshot, Instrument.symbol)
            .join(Instrument, Instrument.id == QuoteSnapshot.instrument_id)
            .order_by(QuoteSnapshot.fetched_at.desc())
            .limit(limit)
        )
        async with self._db.read_session() as session:
            rows = (await session.execute(query)).all()
        return [
            QuoteData(
                symbol=symbol,
                ts=snapshot.ts,
                observed_at=snapshot.fetched_at,
                price=snapshot.price,
                bid=snapshot.bid,
                ask=snapshot.ask,
                open=snapshot.open,
                high=snapshot.high,
                low=snapshot.low,
                prev_close=snapshot.prev_close,
                volume=snapshot.volume,
                market_state=snapshot.market_state or "closed",
                source=snapshot.source,
            )
            for snapshot, symbol in rows
        ]

    # ------------------------------------------------------------------ news

    async def upsert_news(self, items: Sequence[NewsData], *, instrument_id: int | None, fetched_at: datetime) -> int:
        """Stores headlines keyed by ``uid``; a known headline only gets the new ``fetched_at``."""
        rows = [
            {
                "uid": item.uid[:64],
                "instrument_id": instrument_id,
                "symbol": item.symbol[:32],
                "published_at": item.published_at,
                "title": item.title[:500],
                "url": item.url[:1000],
                "source": item.source[:100],
                "summary": item.summary,
                "fetched_at": fetched_at,
            }
            for item in {item.uid: item for item in items}.values()
        ]
        statement = self._upsert(NewsItem, ["uid"], ["fetched_at"])
        for chunk in _chunks(rows, _ROW_CHUNK):
            async with self._db.write_session() as session:
                await session.execute(statement, list(chunk))
        return len(rows)

    async def read_news(
        self, symbol: str | None = None, *, limit: int = 20, before: datetime | None = None
    ) -> list[NewsData]:
        """Headlines newest first: of one symbol, or of every symbol when ``symbol`` is ``None``."""
        if limit <= 0:
            return []
        query = select(NewsItem)
        if symbol is not None:
            query = query.where(NewsItem.symbol == symbol)
        if before is not None:
            query = query.where(NewsItem.published_at < before)
        async with self._db.read_session() as session:
            rows = (
                await session.execute(query.order_by(NewsItem.published_at.desc(), NewsItem.id).limit(limit))
            ).scalars()
            return [
                NewsData(
                    uid=row.uid,
                    symbol=row.symbol,
                    published_at=row.published_at,
                    title=row.title,
                    url=row.url,
                    source=row.source,
                    summary=row.summary,
                )
                for row in rows
            ]

    async def news_fetched_at(self, symbol: str) -> datetime | None:
        """When headlines of ``symbol`` (``""`` = general market news) were last fetched."""
        async with self._db.read_session() as session:
            value: datetime | None = (
                await session.execute(select(func.max(NewsItem.fetched_at)).where(NewsItem.symbol == symbol))
            ).scalar_one_or_none()
        return value

    # ------------------------------------------------------------------ fundamentals

    async def get_fundamentals(self, instrument_id: int, kind: str) -> FundamentalsRecord | None:
        async with self._db.read_session() as session:
            row = await session.get(Fundamentals, (instrument_id, kind))
            if row is None:
                return None
            return FundamentalsRecord(
                payload=dict(row.payload or {}), source=row.source, fetched_at=row.fetched_at, as_of=row.as_of
            )

    async def put_fundamentals(
        self,
        instrument_id: int,
        kind: str,
        payload: Mapping[str, Any],
        *,
        source: str,
        fetched_at: datetime,
        as_of: datetime | None = None,
    ) -> None:
        statement = self._upsert(Fundamentals, ["instrument_id", "kind"], ["payload", "as_of", "source", "fetched_at"])
        row = {
            "instrument_id": instrument_id,
            "kind": kind,
            "payload": dict(payload),
            "as_of": as_of,
            "source": source[:32],
            "fetched_at": fetched_at,
        }
        async with self._db.write_session() as session:
            await session.execute(statement, [row])

    # ------------------------------------------------------------------ provider health

    async def read_provider_states(self) -> dict[str, ProviderStateRecord]:
        async with self._db.read_session() as session:
            rows = (await session.execute(select(ProviderState))).scalars()
            return {
                row.provider: ProviderStateRecord(
                    provider=row.provider,
                    ok_count=row.ok_count,
                    error_count=row.error_count,
                    last_ok_at=row.last_ok_at,
                    last_error_at=row.last_error_at,
                    last_error=row.last_error,
                    cooldown_until=row.cooldown_until,
                )
                for row in rows
            }

    async def write_provider_states(self, records: Sequence[ProviderStateRecord]) -> None:
        if not records:
            return
        statement = self._upsert(
            ProviderState,
            ["provider"],
            ["ok_count", "error_count", "last_ok_at", "last_error_at", "last_error", "cooldown_until"],
        )
        rows = [
            {
                "provider": record.provider[:32],
                "ok_count": record.ok_count,
                "error_count": record.error_count,
                "last_ok_at": record.last_ok_at,
                "last_error_at": record.last_error_at,
                "last_error": record.last_error,
                "cooldown_until": record.cooldown_until,
            }
            for record in records
        ]
        async with self._db.write_session() as session:
            await session.execute(statement, rows)

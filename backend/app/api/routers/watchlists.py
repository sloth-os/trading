"""Watchlists: the caller's named, ordered lists of instruments.

Symbols are resolved through the market data facade before a write transaction starts, so a list can only
hold instruments the platform knows and no upstream call is made while the database is locked.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Final

from fastapi import APIRouter, Depends, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import Context, rate_limit_user, require_scope
from app.api.schemas.common import Message, Page
from app.api.schemas.market import (
    WatchlistCreateIn,
    WatchlistItemOut,
    WatchlistItemsIn,
    WatchlistOut,
    WatchlistUpdateIn,
)
from app.api.state import AppContext
from app.core.errors import Conflict, NotFound, ServiceUnavailable, ValidationFailed
from app.db.models import Instrument, User, Watchlist, WatchlistItem
from app.db.types import code_point_order
from app.marketdata.api import MarketData
from app.marketdata.symbols import normalize_symbol
from app.marketdata.types import InstrumentRef

__all__ = ["MAX_ITEMS", "MAX_WATCHLISTS", "router", "watched_instruments"]

router = APIRouter(prefix="/watchlists", tags=["watchlists"])

MAX_WATCHLISTS: Final = 20
MAX_ITEMS: Final = 200


def _market_data(ctx: AppContext) -> MarketData:
    market_data = ctx.market_data
    if market_data is None:
        raise ServiceUnavailable("Market data is not available.", code="market_data_unavailable")
    facade: MarketData = market_data
    return facade


async def _resolve_all(ctx: AppContext, symbols: Sequence[str]) -> list[InstrumentRef]:
    """Instruments for ``symbols`` in the given order without duplicates; 404 names the unknown ones."""
    if not symbols:
        return []
    found = await _market_data(ctx).resolve_many(list(symbols))
    unknown = [symbol for symbol in symbols if symbol.strip().upper() not in found]
    if unknown:
        raise NotFound(
            f"Unknown symbol: {', '.join(unknown[:5])}.", code="unknown_symbol", details={"symbols": unknown}
        )
    ordered: dict[int, InstrumentRef] = {}
    for symbol in symbols:
        ref = found[symbol.strip().upper()]
        ordered.setdefault(ref.id, ref)
    return list(ordered.values())


async def _owned(session: AsyncSession, user_id: int, watchlist_id: int) -> Watchlist:
    row = await session.get(Watchlist, watchlist_id)
    if row is None or row.user_id != user_id:
        raise NotFound("Watchlist not found.", code="watchlist_not_found")
    return row


async def _check_name_free(session: AsyncSession, user_id: int, name: str, *, except_id: int | None = None) -> None:
    query = select(Watchlist.id).where(Watchlist.user_id == user_id, Watchlist.name == name)
    if except_id is not None:
        query = query.where(Watchlist.id != except_id)
    if await session.scalar(query) is not None:
        raise Conflict("You already have a watchlist with this name.", code="already_exists")


async def _move(session: AsyncSession, user_id: int, row: Watchlist, position: int) -> None:
    """Put ``row`` at ``position`` among the user's lists and renumber them without gaps."""
    others = [
        other
        for other in await session.scalars(
            select(Watchlist).where(Watchlist.user_id == user_id).order_by(Watchlist.position, Watchlist.id)
        )
        if other.id != row.id
    ]
    others.insert(min(position, len(others)), row)
    for index, other in enumerate(others):
        other.position = index


def _clean_name(name: str) -> str:
    cleaned = " ".join(name.split())
    if not cleaned:
        raise ValidationFailed(
            "The name must not be empty.",
            code="invalid_name",
            details={"fields": [{"field": "body.name", "message": "must not be empty", "type": "invalid_name"}]},
        )
    return cleaned


async def _read(session: AsyncSession, user_id: int, watchlist_id: int | None = None) -> list[WatchlistOut]:
    query = select(Watchlist).where(Watchlist.user_id == user_id)
    if watchlist_id is not None:
        query = query.where(Watchlist.id == watchlist_id)
    lists = (await session.scalars(query.order_by(Watchlist.position, Watchlist.id))).all()
    items: dict[int, list[WatchlistItemOut]] = {row.id: [] for row in lists}
    if lists:
        rows = await session.execute(
            select(WatchlistItem, Instrument.symbol, Instrument.name, Instrument.asset_class)
            .join(Instrument, Instrument.id == WatchlistItem.instrument_id)
            .where(WatchlistItem.watchlist_id.in_(list(items)))
            .order_by(WatchlistItem.position, WatchlistItem.added_at, WatchlistItem.instrument_id)
        )
        for item, symbol, name, asset_class in rows:
            items[item.watchlist_id].append(
                WatchlistItemOut(
                    symbol=symbol, name=name, asset_class=asset_class, position=item.position, added_at=item.added_at
                )
            )
    return [
        WatchlistOut(id=row.id, name=row.name, position=row.position, created_at=row.created_at, items=items[row.id])
        for row in lists
    ]


async def _append(session: AsyncSession, watchlist_id: int, instruments: Sequence[InstrumentRef]) -> None:
    """Put the instruments the list does not hold yet at its end; all of them or, when it gets full, none."""
    await session.get(Watchlist, watchlist_id, with_for_update=True)  # one addition at a time (PostgreSQL)
    held = {
        item.instrument_id: item.position
        for item in await session.scalars(select(WatchlistItem).where(WatchlistItem.watchlist_id == watchlist_id))
    }
    added = [ref for ref in instruments if ref.id not in held]
    if len(held) + len(added) > MAX_ITEMS:
        raise Conflict(f"A watchlist holds at most {MAX_ITEMS} symbols.", code="watchlist_full")
    start = max(held.values(), default=-1) + 1
    session.add_all(
        WatchlistItem(watchlist_id=watchlist_id, instrument_id=ref.id, position=start + offset)
        for offset, ref in enumerate(added)
    )


async def _one(ctx: AppContext, user_id: int, watchlist_id: int) -> WatchlistOut:
    async with ctx.db.read_session() as session:
        found = await _read(session, user_id, watchlist_id)
    if not found:
        raise NotFound("Watchlist not found.", code="watchlist_not_found")
    return found[0]


async def watched_instruments(session: AsyncSession, user_id: int, *, limit: int = MAX_ITEMS) -> list[tuple[str, str]]:
    """``(symbol, name)`` of the instruments on any of the user's watchlists, without duplicates."""
    rows = await session.execute(
        select(Instrument.symbol, Instrument.name)
        .join(WatchlistItem, WatchlistItem.instrument_id == Instrument.id)
        .join(Watchlist, Watchlist.id == WatchlistItem.watchlist_id)
        .where(Watchlist.user_id == user_id)
        .group_by(Instrument.id)
        .order_by(code_point_order(Instrument.symbol))
        .limit(limit)
    )
    return [(symbol, name) for symbol, name in rows]


@router.get("", response_model=Page[WatchlistOut])
async def list_watchlists(user: Annotated[User, require_scope("read")], ctx: Context) -> Page[WatchlistOut]:
    """The caller's watchlists in their own order, each with its symbols."""
    async with ctx.db.read_session() as session:
        return Page[WatchlistOut](items=await _read(session, user.id))


@router.post(
    "",
    response_model=WatchlistOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def create_watchlist(
    body: WatchlistCreateIn, user: Annotated[User, require_scope("trade")], ctx: Context
) -> WatchlistOut:
    """Create a watchlist, optionally with its first symbols."""
    name = _clean_name(body.name)
    instruments = await _resolve_all(ctx, body.symbols)
    async with ctx.db.write_session() as session:
        count = await session.scalar(select(func.count()).select_from(Watchlist).where(Watchlist.user_id == user.id))
        if (count or 0) >= MAX_WATCHLISTS:
            raise Conflict(f"At most {MAX_WATCHLISTS} watchlists are allowed.", code="watchlist_limit_reached")
        await _check_name_free(session, user.id, name)
        row = Watchlist(user_id=user.id, name=name, position=count or 0)
        session.add(row)
        await session.flush()
        session.add_all(
            WatchlistItem(watchlist_id=row.id, instrument_id=ref.id, position=index)
            for index, ref in enumerate(instruments)
        )
        watchlist_id = row.id
    return await _one(ctx, user.id, watchlist_id)


@router.patch("/{watchlist_id}", response_model=WatchlistOut)
async def update_watchlist(
    watchlist_id: int, body: WatchlistUpdateIn, user: Annotated[User, require_scope("trade")], ctx: Context
) -> WatchlistOut:
    """Rename a watchlist, move it among the caller's lists, or replace its symbols in a new order."""
    name = None if body.name is None else _clean_name(body.name)
    instruments = None if body.symbols is None else await _resolve_all(ctx, body.symbols)
    async with ctx.db.write_session() as session:
        row = await _owned(session, user.id, watchlist_id)
        if name is not None and name != row.name:
            await _check_name_free(session, user.id, name, except_id=row.id)
            row.name = name
        if body.position is not None:
            await _move(session, user.id, row, body.position)
        if instruments is not None:
            existing = {
                item.instrument_id: item
                for item in await session.scalars(
                    select(WatchlistItem).where(WatchlistItem.watchlist_id == watchlist_id)
                )
            }
            keep = {ref.id for ref in instruments}
            for instrument_id, item in existing.items():
                if instrument_id not in keep:
                    await session.delete(item)
            for index, ref in enumerate(instruments):
                kept = existing.get(ref.id)
                if kept is None:
                    session.add(WatchlistItem(watchlist_id=watchlist_id, instrument_id=ref.id, position=index))
                else:
                    kept.position = index
    return await _one(ctx, user.id, watchlist_id)


@router.delete("/{watchlist_id}", response_model=Message)
async def delete_watchlist(watchlist_id: int, user: Annotated[User, require_scope("trade")], ctx: Context) -> Message:
    async with ctx.db.write_session() as session:
        row = await _owned(session, user.id, watchlist_id)
        await session.execute(delete(WatchlistItem).where(WatchlistItem.watchlist_id == row.id))
        await session.delete(row)
    return Message()


@router.post("/{watchlist_id}/items", response_model=WatchlistOut, dependencies=[Depends(rate_limit_user("write"))])
async def add_watchlist_items(
    watchlist_id: int, body: WatchlistItemsIn, user: Annotated[User, require_scope("trade")], ctx: Context
) -> WatchlistOut:
    """Add symbols at the end of the list, keeping whatever it holds by then. Symbols already listed stay where
    they are. When the list would get too long, nothing is added (409 `watchlist_full`)."""
    async with ctx.db.read_session() as session:
        await _owned(session, user.id, watchlist_id)
    instruments = await _resolve_all(ctx, body.symbols)
    async with ctx.db.write_session() as session:
        await _owned(session, user.id, watchlist_id)
        await _append(session, watchlist_id, instruments)
    return await _one(ctx, user.id, watchlist_id)


@router.put("/{watchlist_id}/items/{symbol}", response_model=WatchlistOut)
async def add_watchlist_item(
    watchlist_id: int, symbol: str, user: Annotated[User, require_scope("trade")], ctx: Context
) -> WatchlistOut:
    """Add a symbol at the end of the list. Adding a symbol that is already listed changes nothing."""
    async with ctx.db.read_session() as session:
        await _owned(session, user.id, watchlist_id)
    instrument = (await _resolve_all(ctx, [symbol[:64]]))[0]
    async with ctx.db.write_session() as session:
        await _owned(session, user.id, watchlist_id)
        await _append(session, watchlist_id, [instrument])
    return await _one(ctx, user.id, watchlist_id)


@router.delete("/{watchlist_id}/items/{symbol}", response_model=WatchlistOut)
async def remove_watchlist_item(
    watchlist_id: int, symbol: str, user: Annotated[User, require_scope("trade")], ctx: Context
) -> WatchlistOut:
    """Remove a symbol from the list (404 `watchlist_item_not_found` when it is not on it)."""
    not_listed = NotFound("This symbol is not on the watchlist.", code="watchlist_item_not_found")
    try:
        canonical = normalize_symbol(symbol[:64])
    except ValueError:
        raise not_listed from None
    async with ctx.db.write_session() as session:
        await _owned(session, user.id, watchlist_id)
        instrument_id = await session.scalar(
            select(WatchlistItem.instrument_id)
            .join(Instrument, Instrument.id == WatchlistItem.instrument_id)
            .where(WatchlistItem.watchlist_id == watchlist_id, Instrument.symbol == canonical)
        )
        if instrument_id is None:
            raise not_listed
        await session.execute(
            delete(WatchlistItem).where(
                WatchlistItem.watchlist_id == watchlist_id, WatchlistItem.instrument_id == instrument_id
            )
        )
    return await _one(ctx, user.id, watchlist_id)

"""Market data as of a world's clock.

Every read takes ``world_id`` (default: the live world) and goes through the simulator's
:class:`~app.sim.market_view.WorldMarket`, which clips bars, quotes, corporate actions and news to the
world's present. Nothing here reads the market data facade for a replay world directly, so a chart or an
indicator can never show a bar after the world clock.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Annotated, Any, Final

import numpy as np
from fastapi import APIRouter, Depends, Query, Request

from app.api.deps import Context, rate_limit_user, require_scope
from app.api.routers.watchlists import watched_instruments
from app.api.routers.worlds import Sim
from app.api.schemas.market import (
    BarOut,
    BarsOut,
    Basis,
    ClockOut,
    CoverageOut,
    ExpressionErrorOut,
    FundamentalsOut,
    IndicatorIn,
    IndicatorOut,
    IndicatorsIn,
    IndicatorsOut,
    InstrumentOut,
    MissingDetail,
    MoverOut,
    NewsOut,
    OverviewOut,
    QuoteOut,
    QuotesOut,
    ScreenExpressionOut,
    ScreenIn,
    ScreenOut,
    ScreenRowOut,
    SearchHitOut,
    SkippedSymbolOut,
    SymbolsUniverseIn,
    Timeframe,
    WatchlistUniverseIn,
)
from app.api.state import AppContext
from app.core.errors import AppError, NotFound, ServiceUnavailable, ValidationFailed
from app.db.models import User
from app.marketdata.reference import MARKET_INDICES
from app.marketdata.symbols import is_synthetic_symbol
from app.marketdata.types import (
    TIMEFRAME_DAILY,
    ActionData,
    BarData,
    ChartBars,
    InstrumentRef,
    QuoteData,
    date_to_epoch,
)
from app.quant.expr import EvalContext, ExprError, evaluate, parse_expression
from app.sim.market_view import WorldMarket
from app.workbench.screen import (
    INDEX_PROXIES,
    SYNTHETIC_PROXIES,
    ExpressionReport,
    ScreenColumn,
    Screener,
    ScreenQuery,
    Universe,
)

__all__ = ["MAX_QUOTE_SYMBOLS", "dividend_adjusted", "router"]

router = APIRouter(prefix="/market", tags=["market"])

MAX_QUOTE_SYMBOLS: Final = 50
MAX_BARS: Final = 5000
_DEFAULT_BARS: Final = 500
#: Bars an indicator request evaluates on at most (the visible window plus warm-up history).
_MAX_EVAL_BARS: Final = 8000
_MAX_MOVERS: Final = 20
_RATE_BUCKET: Final = "market"


# --- dependencies -----------------------------------------------------------------------------------


def _market_limit(cost: float = 1.0) -> Any:
    """Rate limit for market reads: a bucket of its own so that charts do not starve ordinary writes."""
    inner = rate_limit_user(_RATE_BUCKET, cost=cost)

    async def dependency(request: Request, ctx: Context) -> None:
        _ensure_bucket(ctx)
        await inner(request, ctx)

    return Depends(dependency)


def _ensure_bucket(ctx: AppContext) -> None:
    try:
        ctx.limits.get(_RATE_BUCKET)
    except KeyError:
        ctx.limits.define(_RATE_BUCKET, capacity=300, period_seconds=60)


async def _world_market(
    user: Annotated[User, require_scope("read")],
    sim: Sim,
    world_id: Annotated[int, Query(description="The world whose clock applies (default: the live world).")] = 1,
) -> WorldMarket:
    """The market of a world the caller may read; another user's replay world answers 404."""
    return await sim.market_for(user.id, world_id, at_once=True)


Market = Annotated[WorldMarket, Depends(_world_market)]
ReadUser = Annotated[User, require_scope("read")]


def _invalid(field: str, message: str, code: str) -> ValidationFailed:
    return ValidationFailed(
        message, code=code, details={"fields": [{"field": field, "message": message, "type": code}]}
    )


# --- pure helpers -----------------------------------------------------------------------------------


def dividend_adjusted(bars: BarData, dividends: Sequence[ActionData]) -> BarData:
    """Total-return prices: every bar before a dividend's ex-date is scaled by ``1 - dividend / close``
    of the last bar before that ex-date, so the series is continuous across ex-dates.

    ``bars`` are daily and split-adjusted; ``dividends`` are cash amounts per share on the same basis.
    Volumes are left alone. A dividend whose ex-date precedes the first bar or follows the last one, or
    one that is not smaller than the price it is paid from, changes nothing.
    """
    if bars.is_empty or not dividends:
        return bars
    factors = np.ones(len(bars), dtype=np.float64)
    for action in sorted(dividends, key=lambda item: item.ex_date):
        index = int(np.searchsorted(bars.ts, date_to_epoch(action.ex_date), side="left"))
        if index in (0, len(bars)) or action.value <= 0:
            continue
        previous_close = float(bars.close[index - 1])
        if not previous_close > action.value:
            continue
        factors[:index] *= 1.0 - action.value / previous_close
    return BarData(
        symbol=bars.symbol,
        timeframe=bars.timeframe,
        ts=bars.ts,
        open=bars.open * factors,
        high=bars.high * factors,
        low=bars.low * factors,
        close=bars.close * factors,
        volume=bars.volume,
        source=bars.source,
    )


def _quote_out(quote: QuoteData) -> QuoteOut:
    return QuoteOut(
        symbol=quote.symbol,
        price=quote.price,
        bid=quote.bid,
        ask=quote.ask,
        open=quote.open,
        high=quote.high,
        low=quote.low,
        prev_close=quote.prev_close,
        volume=quote.volume,
        change=quote.change,
        change_pct=quote.change_pct,
        ts=quote.ts,
        observed_at=quote.observed_at,
        market_state=quote.market_state,
        source=quote.source,
        delayed=quote.delayed,
    )


def _split_symbols(text: str) -> list[str]:
    symbols = list(dict.fromkeys(part.strip().upper() for part in text.split(",") if part.strip()))
    if not symbols:
        raise _invalid("query.symbols", "Give at least one symbol.", "invalid_symbols")
    if len(symbols) > MAX_QUOTE_SYMBOLS:
        raise _invalid("query.symbols", f"At most {MAX_QUOTE_SYMBOLS} symbols per request.", "too_many_symbols")
    return symbols


def _safe_url(url: str) -> str:
    """Only web links leave the API; anything else in an external headline is dropped."""
    return url if url.startswith(("https://", "http://")) else ""


def _finite(values: Any) -> list[float | None]:
    return [float(value) if math.isfinite(value) else None for value in np.asarray(values, dtype=np.float64).tolist()]


def _evaluate_indicator(item: IndicatorIn, context: EvalContext, lo: int, hi: int) -> IndicatorOut:
    """One overlay on the bars ``[lo, hi)`` of the evaluated series; failures are reported, not raised."""
    try:
        node = parse_expression(item.expr)
        info = context.check(node)
        result = evaluate(node, context)
    except ExprError as exc:
        return IndicatorOut(
            name=item.name,
            expr=item.expr,
            ok=False,
            error=ExpressionErrorOut(message=exc.message, position=exc.position),
        )
    except (ArithmeticError, ValueError):
        return IndicatorOut(
            name=item.name,
            expr=item.expr,
            ok=False,
            error=ExpressionErrorOut(message="The expression could not be evaluated on this data.", position=None),
        )
    if isinstance(result, float):
        values: list[float | None] = [result if math.isfinite(result) else None] * (hi - lo)
    else:
        values = _finite(result[lo:hi])
    return IndicatorOut(
        name=item.name, expr=item.expr, ok=True, type=info.type.value, warmup=info.warmup, values=values
    )


# --- instruments ------------------------------------------------------------------------------------


@router.get("/search", response_model=list[SearchHitOut], dependencies=[_market_limit()])
async def search_instruments(
    market: Market,
    q: Annotated[str, Query(min_length=1, max_length=64, description="Symbol or part of a name.")],
    limit: Annotated[int, Query(ge=1, le=50)] = 12,
) -> list[SearchHitOut]:
    """Instrument search: the local catalogue first, then the data providers."""
    return [SearchHitOut.model_validate(hit) for hit in await market.search(q, limit=limit)]


@router.get("/instruments/{symbol}", response_model=InstrumentOut, dependencies=[_market_limit()])
async def get_instrument(symbol: str, market: Market, ctx: Context) -> InstrumentOut:
    """Instrument details and the daily history visible in the world. Does not wait for the download of a history."""
    instrument = await market.resolve(symbol[:64])
    coverage: CoverageOut | None
    try:
        # Generated histories are there at once, and whether an instrument has one is part of the answer.
        fetch = ctx.data_mode != "live" or instrument.is_synthetic
        bars = await market.bars(instrument.symbol, allow_fetch=fetch)
    except AppError as exc:
        if exc.status_code < 500:
            raise
        coverage = None
    else:
        coverage = CoverageOut(
            timeframe="1d", first_date=bars.first_date, last_date=bars.last_date, bars=len(bars), source=bars.source
        )
        if bars.is_empty and not fetch:
            coverage = None
    return InstrumentOut(
        symbol=instrument.symbol,
        name=instrument.name,
        exchange=instrument.exchange,
        asset_class=instrument.asset_class,
        currency=instrument.currency,
        timezone=instrument.timezone,
        calendar=instrument.calendar,
        tradable=instrument.tradable,
        shortable=instrument.shortable,
        fractionable=instrument.fractionable,
        synthetic=instrument.is_synthetic or (coverage is not None and coverage.source == "synthetic"),
        world_id=market.view.id,
        coverage=coverage,
    )


# --- prices -----------------------------------------------------------------------------------------


@router.get("/quotes", response_model=QuotesOut, dependencies=[_market_limit()])
async def get_quotes(
    user: ReadUser,
    sim: Sim,
    market: Market,
    symbols: Annotated[str, Query(min_length=1, max_length=1700, description="Comma-separated, at most 50.")],
) -> QuotesOut:
    """Latest prices. In a replay world: the close of the last completed session.

    Asking for a live quote also subscribes the caller to `quote` events of these symbols on the event
    stream for the next few minutes.
    """
    wanted = _split_symbols(symbols)
    resolved = await market.resolve_many(wanted)
    canonical = sorted({ref.symbol for ref in resolved.values()})
    quotes = await market.quotes(canonical) if canonical else {}
    if market.view.is_live and canonical:
        sim.live.watch(canonical, user_id=user.id)
    missing = [symbol for symbol in wanted if symbol not in resolved or resolved[symbol].symbol not in quotes]
    return QuotesOut(
        world_id=market.view.id, quotes=[_quote_out(quotes[symbol]) for symbol in sorted(quotes)], missing=missing
    )


@router.get("/bars", response_model=BarsOut, dependencies=[_market_limit()])
async def get_bars(
    market: Market,
    symbol: Annotated[str, Query(min_length=1, max_length=32)],
    timeframe: Annotated[Timeframe, Query()] = "1d",
    start: Annotated[date | None, Query(description="First session date (inclusive).")] = None,
    end: Annotated[
        date | None, Query(description="Last session date (inclusive); never after the world clock.")
    ] = None,
    limit: Annotated[int | None, Query(ge=1, le=MAX_BARS, description="Return the last `limit` bars.")] = None,
    basis: Annotated[Basis, Query(description="`split`: split-adjusted prices; `total`: also dividends.")] = "split",
    preliminary: Annotated[
        bool,
        Query(
            description="Daily `split` bars without `start` only: at the first use of a symbol, answer with the newest "
            "bars before their splits are checked and before the older history has arrived. For charts."
        ),
    ] = False,
) -> BarsOut:
    """Completed OHLCV bars, oldest first, never later than the world's clock.

    Without `start` and `limit` the last 500 bars are returned; a response holds at most 5000.
    """
    if start is not None and end is not None and start > end:
        raise _invalid("query.start", "start must not be after end.", "invalid_range")
    if limit is None and start is None:
        limit = _DEFAULT_BARS
    chart: ChartBars | None = None
    if basis == "total":
        if timeframe != TIMEFRAME_DAILY:
            raise _invalid("query.basis", "Dividend-adjusted prices exist for daily bars only.", "invalid_basis")
        # Dividends up to the world clock scale earlier bars, including dividends after `end`.
        history = await market.bars(symbol, start=start)
        dividends = await market.actions(history.symbol, start=start, kinds=("dividend",))
        bars = dividend_adjusted(history, dividends).window(None, end)
    elif preliminary and start is None and timeframe == TIMEFRAME_DAILY:
        chart = await market.chart_bars(symbol, end=end, limit=limit)
        bars = chart.bars
    else:
        bars = await market.bars(symbol, start=start, end=end, timeframe=timeframe, limit=limit)
    bars = bars.tail(min(limit or MAX_BARS, MAX_BARS))
    return BarsOut(
        symbol=bars.symbol,
        timeframe=timeframe,
        basis=basis,
        world_id=market.view.id,
        source=bars.source,
        preliminary=chart is not None and chart.preliminary,
        loading=chart is not None and chart.loading,
        bars=[BarOut.model_validate(row) for row in bars.rows()],
    )


@router.post("/indicators", response_model=IndicatorsOut, dependencies=[_market_limit(cost=3.0)])
async def evaluate_indicators(body: IndicatorsIn, user: ReadUser, sim: Sim) -> IndicatorsOut:
    """Evaluate up to 8 strategy-language expressions on a symbol's bars, for chart overlays.

    Each expression is reported on its own: a malformed one carries `error` and does not fail the others.
    Values are aligned with `t`; history before the visible window is used to warm the indicators up.
    """
    market = await sim.market_for(user.id, body.world_id)
    if body.start is not None and body.end is not None and body.start > body.end:
        raise _invalid("body.start", "start must not be after end.", "invalid_range")
    history = (await market.bars(body.symbol, end=body.end, timeframe=body.timeframe)).tail(_MAX_EVAL_BARS)
    try:
        context = EvalContext.from_bars(history, params=body.params)
    except ExprError as exc:
        raise _invalid("body.params", exc.message, "invalid_params") from exc
    hi = len(history)
    lo = 0 if body.start is None else int(np.searchsorted(history.ts, date_to_epoch(body.start), side="left"))
    lo = max(lo, hi - body.limit)
    return IndicatorsOut(
        symbol=history.symbol,
        timeframe=body.timeframe,
        world_id=market.view.id,
        t=[int(ts) for ts in history.ts[lo:hi]],
        series=[_evaluate_indicator(item, context, lo, hi) for item in body.expressions],
    )


# --- screener ---------------------------------------------------------------------------------------


def _screener(ctx: Context) -> Screener:
    screener = ctx.services.get("screener")
    if not isinstance(screener, Screener):
        raise ServiceUnavailable("The screener is not running.", code="workbench_unavailable")
    return screener


def _screen_expression(report: ExpressionReport) -> ScreenExpressionOut:
    return ScreenExpressionOut(
        role=report.role,
        label=report.label,
        expr=report.expr,
        ok=report.ok,
        type=report.type,
        warmup=report.warmup,
        error=None if report.ok else ExpressionErrorOut(message=report.message, position=report.position),
    )


@router.post("/screen", response_model=ScreenOut, dependencies=[Depends(rate_limit_user("expensive"))])
async def screen_market(
    body: ScreenIn, user: ReadUser, sim: Sim, screener: Annotated[Screener, Depends(_screener)]
) -> ScreenOut:
    """Filter and rank up to 200 symbols with strategy-language expressions on their last completed daily bar.

    Expression errors are reported per expression, like those of `POST /market/indicators`: with an invalid
    filter or rank nothing is evaluated, an invalid column stays empty. Symbols that could not be evaluated
    are listed in `skipped` with the reason. History that is not stored yet is fetched in the background:
    while `loading` is not 0, asking again returns more complete results.
    """
    market = await sim.market_for(user.id, body.world_id)
    wanted = body.universe
    if isinstance(wanted, SymbolsUniverseIn):
        universe = Universe(symbols=tuple(wanted.symbols))
    elif isinstance(wanted, WatchlistUniverseIn):
        universe = Universe(watchlist_id=wanted.watchlist_id)
    else:
        universe = Universe(preset=wanted.preset)
    result = await screener.screen(
        user.id,
        market,
        ScreenQuery(
            universe=universe,
            filter=body.filter,
            rank=body.rank,
            descending=body.direction == "desc",
            columns=tuple(ScreenColumn(column.label, column.expr) for column in body.columns),
            limit=body.limit,
        ),
    )
    return ScreenOut(
        world_id=result.world_id,
        as_of_ts=result.as_of,
        last_session=result.last_session,
        universe=result.universe,
        requested=result.requested,
        evaluated=result.evaluated,
        passed=result.passed,
        loading=result.loading,
        sources=list(result.sources),
        expressions=[_screen_expression(report) for report in result.expressions],
        rows=[ScreenRowOut.model_validate(row) for row in result.rows],
        skipped=[SkippedSymbolOut.model_validate(item) for item in result.skipped],
    )


# --- reference data ---------------------------------------------------------------------------------


@router.get("/news", response_model=list[NewsOut], dependencies=[_market_limit()])
async def list_news(
    market: Market,
    symbol: Annotated[str | None, Query(min_length=1, max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[NewsOut]:
    """Headlines, newest first, published before the world's present (market-wide without `symbol`)."""
    return [
        NewsOut(
            uid=item.uid,
            symbol=item.symbol,
            published_at=item.published_at,
            title=item.title,
            url=_safe_url(item.url),
            source=item.source,
            summary=item.summary,
        )
        for item in await market.news(symbol, limit=limit)
    ]


def _missing_details(
    instrument: InstrumentRef, profile: Mapping[str, Any], financials: Mapping[str, Any], *, has_news: bool
) -> list[MissingDetail]:
    """What a page about a real instrument would show but none of the answering sources offers."""
    missing: list[MissingDetail] = []
    if instrument.asset_class == "equity" and not profile.get("sector"):
        missing.append("sector")
    if instrument.asset_class in ("equity", "etf") and not profile.get("description"):
        missing.append("description")
    if instrument.asset_class == "equity" and not financials:
        missing.append("statements")
    if not has_news:
        missing.append("headlines")
    return missing


@router.get("/fundamentals/{symbol}", response_model=FundamentalsOut, dependencies=[_market_limit()])
async def get_fundamentals(symbol: str, sim: Sim, market: Market) -> FundamentalsOut:
    """Profile and key financial figures. Replay worlds withhold what is not stored point in time; `missing`
    names what none of the sources that answer at the moment offers."""
    instrument = await market.resolve(symbol[:64])
    profile = dict(await market.profile(instrument.symbol))
    financials = dict(await market.financials(instrument.symbol))
    withheld = [str(reason) for part in (profile, financials) for reason in part.pop("withheld", None) or []]
    md = sim.market_data
    missing: list[MissingDetail] = []
    # A replay world says in `withheld` what it hides; generated instruments have nothing more to show.
    if market.view.is_live and md.mode != "synthetic" and not instrument.is_synthetic:
        missing = _missing_details(instrument, profile, financials, has_news=md.has_news_source(instrument))
    return FundamentalsOut(
        symbol=instrument.symbol,
        world_id=market.view.id,
        profile=profile,
        financials=financials,
        withheld=withheld,
        missing=missing,
    )


# --- overview and clock -----------------------------------------------------------------------------


async def _cached_movers(
    sim: Sim, market: WorldMarket, user_id: int, listed: Sequence[tuple[str, str]], *, generate: bool
) -> list[MoverOut]:
    """Prices for ``(symbol, name)`` pairs from data that is already at hand.

    Live world: the quotes in memory; the symbols are handed to the poller, so missing ones appear after
    its next round. Replay world: the last two cached bars up to the world clock. Neither path asks a
    provider on behalf of this request, but with ``generate`` a replay world makes the generated histories
    that nobody has used so far: no source would ever deliver them.
    """
    movers: list[MoverOut] = []
    if market.view.is_live:
        sim.live.watch([symbol for symbol, _ in listed], user_id=user_id)
        for symbol, name in listed:
            quote = sim.market_data.cached_quote(symbol)
            if quote is not None:
                movers.append(
                    MoverOut(symbol=symbol, name=name, price=quote.price, change_pct=quote.change_pct, ts=quote.ts)
                )
        return movers

    async def closes(symbol: str) -> BarData | None:
        try:
            return await market.bars(symbol, limit=2, allow_fetch=generate)
        except NotFound:
            return None

    series = await asyncio.gather(*(closes(symbol) for symbol, _ in listed))
    for (symbol, name), bars in zip(listed, series, strict=True):
        if bars is None or bars.is_empty:
            continue
        price = float(bars.close[-1])
        previous = float(bars.close[-2]) if len(bars) > 1 else 0.0
        movers.append(
            MoverOut(
                symbol=symbol,
                name=name,
                price=price,
                change_pct=price / previous - 1.0 if previous > 0 else None,
                ts=market.view.now,
            )
        )
    return movers


@router.get("/overview", response_model=OverviewOut, dependencies=[_market_limit()])
async def get_market_overview(user: ReadUser, ctx: Context, sim: Sim, market: Market) -> OverviewOut:
    """The main indices, broad-market proxies and the biggest moves on the caller's watchlists, from cached
    or generated data only. While `loading` is not 0, asking again soon returns more."""
    synthetic_only = market.view.synthetic_only
    async with ctx.db.read_session() as session:
        watched = await watched_instruments(session, user.id)
    if synthetic_only:
        watched = [(symbol, name) for symbol, name in watched if is_synthetic_symbol(symbol)]
    proxies = SYNTHETIC_PROXIES if synthetic_only else (*MARKET_INDICES, *INDEX_PROXIES)
    generated = synthetic_only or sim.market_data.mode == "synthetic"
    indices = await _cached_movers(sim, market, user.id, proxies, generate=generated)
    # The generated market has a few dozen instruments. Two hundred stand-ins for real ones would take half a minute.
    watchlist = await _cached_movers(sim, market, user.id, watched, generate=synthetic_only)
    watchlist.sort(key=lambda mover: abs(mover.change_pct or 0.0), reverse=True)
    listed = {symbol for symbol, _ in (*proxies, *watched)}
    loading = sim.market_data.loading(listed, history=not market.view.is_live)
    return OverviewOut(
        world_id=market.view.id,
        now_ts=market.view.now,
        indices=indices,
        watchlist=watchlist[:_MAX_MOVERS],
        loading=len(loading),
    )


@router.get("/clock", response_model=ClockOut)
async def get_market_clock(market: Market) -> ClockOut:
    """Session state of the world's calendar, the next open and close, and the world's clock."""
    clock = market.clock()
    return ClockOut(
        world_id=clock.world_id,
        kind=clock.kind,
        now_ts=clock.now,
        state=clock.state,
        last_session=clock.last_session,
        next_open_ts=clock.next_open,
        next_close_ts=clock.next_close,
        status=clock.status,
        phase=clock.phase,
        calendar=market.view.calendar,
    )

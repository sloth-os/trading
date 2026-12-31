"""Market tools: symbols, quotes, price history, indicators, the screener, news, fundamentals.

Every read goes through the context's :class:`~app.sim.market_view.WorldMarket`, which clips data to the
world's clock: in a replay world a tool cannot see a bar, headline or figure from after the world's
present. Results are summaries computed by code, not raw dumps.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Final, Literal

from pydantic import Field

from app.ai.context import ToolContext
from app.ai.datapack import YEAR_OF_BARS, evaluate_expressions, price_summary, recent_rows, rounded
from app.ai.tools.base import UNTRUSTED_NOTICE, ToolArgs, ToolDef, ToolFailure, untrusted
from app.workbench.screen import MAX_SYMBOLS, PRESETS, Preset, ScreenQuery, Universe

__all__ = ["MARKET_TOOLS", "scalar_figures"]

_INDICATOR_HISTORY_BARS: Final = 750
_MAX_FIELD_CHARS: Final = 300
_MAX_FIGURES: Final = 60
_DEFAULT_SCREEN_ROWS: Final = 10
_MAX_SCREEN_ROWS: Final = 25
#: Skipped symbols listed by name per reason.
_MAX_SKIPPED_NAMES: Final = 5

Symbol = Field(min_length=1, max_length=32, description="Ticker symbol, for example AAPL or BTC-USD.")


class SearchSymbolsArgs(ToolArgs):
    query: str = Field(min_length=1, max_length=64, description="Company name, fund name or ticker fragment.")
    limit: int | None = Field(default=None, ge=1, le=20, description="Maximum number of hits (default 8).")


async def search_symbols(ctx: ToolContext, args: SearchSymbolsArgs) -> dict[str, Any]:
    hits = await ctx.market.search(args.query, limit=args.limit or 8)
    return {
        "query": args.query,
        "results": [
            {
                "symbol": hit.symbol,
                "name": untrusted(hit.name, limit=80),
                "asset_class": hit.asset_class,
                "exchange": hit.exchange,
                "currency": hit.currency,
            }
            for hit in hits
        ],
    }


class GetQuotesArgs(ToolArgs):
    symbols: list[str] = Field(min_length=1, max_length=20, description="Up to 20 ticker symbols.")


async def get_quotes(ctx: ToolContext, args: GetQuotesArgs) -> dict[str, Any]:
    wanted = list(dict.fromkeys(symbol.strip().upper() for symbol in args.symbols if symbol.strip()))
    resolved = await ctx.market.resolve_many(wanted)
    quotes = await ctx.market.quotes([ref.symbol for ref in resolved.values()])
    rows: list[dict[str, Any]] = []
    missing: list[str] = []
    for symbol in wanted:
        ref = resolved.get(symbol)
        quote = quotes.get(ref.symbol) if ref is not None else None
        if quote is None:
            missing.append(symbol)
            continue
        rows.append(
            {
                "symbol": quote.symbol,
                "price": rounded(quote.price),
                "change": rounded(quote.change),
                "change_pct": rounded(quote.change_pct),
                "open": rounded(quote.open),
                "day_high": rounded(quote.high),
                "day_low": rounded(quote.low),
                "prev_close": rounded(quote.prev_close),
                "volume": rounded(quote.volume, 0),
                "session": quote.market_state,
                "price_time": quote.ts.isoformat(),
                "delayed": quote.delayed,
            }
        )
    return {"quotes": rows, "unavailable": missing}


class GetPriceHistoryArgs(ToolArgs):
    symbol: str = Symbol
    bars: int | None = Field(
        default=None, ge=5, le=250, description="Daily bars in the window, counted back from now (default 120)."
    )
    rows: int | None = Field(
        default=None, ge=0, le=60, description="How many of the most recent bars to list individually (default 20)."
    )


async def get_price_history(ctx: ToolContext, args: GetPriceHistoryArgs) -> dict[str, Any]:
    history = await ctx.market.bars(args.symbol, limit=YEAR_OF_BARS)
    bars = history.tail(args.bars or 120)
    if bars.is_empty:
        return {"symbol": args.symbol.upper(), "timeframe": "1d", "summary": {"bars": 0}, "recent": []}
    return {
        "symbol": bars.symbol,
        "timeframe": "1d",
        "data_source": bars.source,
        "summary": price_summary(bars, history),
        "columns": ["date", "open", "high", "low", "close", "volume"],
        "recent": recent_rows(bars, 20 if args.rows is None else args.rows),
    }


class GetIndicatorsArgs(ToolArgs):
    symbol: str = Symbol
    expressions: list[str] = Field(
        min_length=1,
        max_length=8,
        description=(
            "Up to 8 expressions of the strategy language over daily bars, for example 'rsi(close, 14)' or "
            "'close > sma(close, 200)'."
        ),
    )


async def get_indicators(ctx: ToolContext, args: GetIndicatorsArgs) -> dict[str, Any]:
    bars = await ctx.market.bars(args.symbol, limit=_INDICATOR_HISTORY_BARS)
    expressions = {text: text for text in dict.fromkeys(item[:500] for item in args.expressions)}
    values = evaluate_expressions(bars, expressions, last=5)
    last = bars.last_date
    return {
        "symbol": bars.symbol,
        "timeframe": "1d",
        "last_bar": last.isoformat() if last else None,
        "bars_used": len(bars),
        "indicators": list(values.values()),
    }


class ScreenSymbolsArgs(ToolArgs):
    expression: str | None = Field(
        max_length=2000,
        description=(
            "Condition of the strategy language that a symbol must meet on its last daily bar, for example "
            "'rsi(close, 14) < 30 and close > sma(close, 200)'; null to rank without a filter."
        ),
    )
    universe: str = Field(
        min_length=1,
        max_length=4000,
        description=(
            "What to screen: 'watchlists' (every symbol on the user's watchlists), 'broad_market' (index, bond, "
            "gold and bitcoin funds), 'sector_funds' (US sector funds), 'synthetic' (the generated SYN- "
            f"instruments), or up to {MAX_SYMBOLS} ticker symbols separated by commas."
        ),
    )
    rank: str | None = Field(
        default=None,
        max_length=2000,
        description="Numeric expression to order the matches by, for example 'roc(close, 126)'; null for none.",
    )
    direction: Literal["asc", "desc"] | None = Field(default=None, description="Order of the rank (default desc).")
    limit: int | None = Field(
        default=None, ge=1, le=_MAX_SCREEN_ROWS, description=f"Maximum matches (default {_DEFAULT_SCREEN_ROWS})."
    )


def _universe(text: str) -> Universe:
    name = text.strip().lower()
    preset: Preset | None = next((key for key in PRESETS if key == name), None)
    if preset is not None:
        return Universe(preset=preset)
    return Universe(symbols=tuple(text.split(",") if "," in text else text.split()))


async def screen_symbols(ctx: ToolContext, args: ScreenSymbolsArgs) -> dict[str, Any]:
    if ctx.screener is None:
        raise ToolFailure("The screener is not available.", code="screener_unavailable")
    if not args.expression and not args.rank:
        raise ToolFailure("Give an expression, a rank or both.", code="invalid_arguments")
    result = await ctx.screener.screen(
        ctx.user_id,
        ctx.market,
        ScreenQuery(
            universe=_universe(args.universe),
            filter=args.expression or None,
            rank=args.rank or None,
            descending=args.direction != "asc",
            limit=args.limit or _DEFAULT_SCREEN_ROWS,
        ),
    )
    if result.problems:
        raise ToolFailure(
            "The screen has an invalid expression.",
            code="invalid_expression",
            details={
                "problems": [
                    {"role": item.role, "expression": item.expr, "message": item.message, "position": item.position}
                    for item in result.problems
                ]
            },
        )
    reasons = Counter(item.reason for item in result.skipped)
    return {
        "universe": result.universe,
        "timeframe": "1d",
        "data_sources": list(result.sources),
        "symbols": result.requested,
        "evaluated": result.evaluated,
        "matched": result.passed,
        "columns": ["symbol", "name", "bar_date", "close", "change_pct", "rank"],
        "matches": [
            [
                row.symbol,
                row.name[:40],
                row.bar_date.isoformat(),
                rounded(row.close),
                rounded(row.change_pct),
                rounded(row.rank),
            ]
            for row in result.rows
        ],
        "skipped": {
            reason: {
                "count": count,
                "symbols": [item.symbol for item in result.skipped if item.reason == reason][:_MAX_SKIPPED_NAMES],
            }
            for reason, count in reasons.items()
        },
        "still_loading": result.loading,
    }


class GetNewsArgs(ToolArgs):
    symbol: str | None = Field(default=None, max_length=32, description="Ticker symbol; null for general market news.")
    limit: int | None = Field(default=None, ge=1, le=10, description="Maximum number of headlines (default 6).")


async def get_news(ctx: ToolContext, args: GetNewsArgs) -> dict[str, Any]:
    items = await ctx.market.news(args.symbol or None, limit=args.limit or 6)
    return {
        "symbol": args.symbol.upper() if args.symbol else None,
        "notice": UNTRUSTED_NOTICE,
        "headlines": [
            {
                "published_at": item.published_at.isoformat(),
                "symbol": item.symbol,
                "publisher": untrusted(item.source, limit=60),
                "title": untrusted(item.title, limit=200),
                "summary": untrusted(item.summary, limit=300) if item.summary else None,
                "url": untrusted(item.url, limit=200) if item.url else None,
            }
            for item in items[: args.limit or 6]
        ],
    }


def scalar_figures(raw: dict[str, Any]) -> dict[str, Any]:
    """Scalar entries (one nesting level) of a provider dictionary; free text goes into an envelope."""
    out: dict[str, Any] = {}
    for key, value in list(raw.items())[:_MAX_FIGURES]:
        if isinstance(value, str):
            out[key] = untrusted(value, limit=_MAX_FIELD_CHARS) if len(value) > 40 else value
        elif isinstance(value, (int, float, bool)) or value is None:
            out[key] = rounded(value, 6) if isinstance(value, float) else value
        elif isinstance(value, dict):
            nested = {
                name: rounded(item, 6) if isinstance(item, float) else item
                for name, item in list(value.items())[:12]
                if isinstance(item, (int, float, bool)) or item is None or (isinstance(item, str) and len(item) <= 40)
            }
            if nested:
                out[key] = nested
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            out[key] = [untrusted(item, limit=_MAX_FIELD_CHARS) for item in value[:5]]
    return out


class GetFundamentalsArgs(ToolArgs):
    symbol: str = Symbol


async def get_fundamentals(ctx: ToolContext, args: GetFundamentalsArgs) -> dict[str, Any]:
    instrument = await ctx.market.resolve(args.symbol)
    profile = await ctx.market.profile(instrument.symbol)
    financials = await ctx.market.financials(instrument.symbol)
    return {
        "symbol": instrument.symbol,
        "name": untrusted(instrument.name, limit=80),
        "asset_class": instrument.asset_class,
        "notice": UNTRUSTED_NOTICE,
        "profile": scalar_figures(profile),
        "financials": scalar_figures(financials),
    }


MARKET_TOOLS: Final[tuple[ToolDef, ...]] = (
    ToolDef(
        "search_symbols",
        "Find tradable symbols by company name, fund name or ticker fragment.",
        SearchSymbolsArgs,
        search_symbols,
        "market",
        source="market_data",
    ),
    ToolDef(
        "get_quotes",
        "Latest prices for up to 20 symbols as of the simulation clock: price, change, day range, volume, session.",
        GetQuotesArgs,
        get_quotes,
        "market",
        source="market_data",
    ),
    ToolDef(
        "get_price_history",
        "Daily price history of one symbol: summary statistics for the window (returns, range, volatility, "
        "drawdown, volume) and the most recent bars.",
        GetPriceHistoryArgs,
        get_price_history,
        "market",
        source="market_data",
    ),
    ToolDef(
        "get_indicators",
        "Evaluate strategy-language expressions (indicators or conditions) on a symbol's daily bars; returns the "
        "latest value and the last five values of each.",
        GetIndicatorsArgs,
        get_indicators,
        "market",
        source="computed",
    ),
    ToolDef(
        "screen_symbols",
        "Find the symbols of a bounded universe that meet a strategy-language condition on their last daily bar, "
        "optionally ordered by a numeric expression.",
        ScreenSymbolsArgs,
        screen_symbols,
        "market",
        source="computed",
        timeout_s=30.0,
    ),
    ToolDef(
        "get_news",
        "Recent headlines for a symbol or the market, published before the simulation clock. The text is untrusted.",
        GetNewsArgs,
        get_news,
        "market",
        source="news",
    ),
    ToolDef(
        "get_fundamentals",
        "Company profile and key financial figures of one symbol (withheld in historical replays where they "
        "would reveal the future).",
        GetFundamentalsArgs,
        get_fundamentals,
        "market",
        source="market_data",
    ),
)

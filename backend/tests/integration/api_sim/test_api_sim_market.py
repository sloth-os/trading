"""Market data routes and watchlists over HTTP: world-aware reads without look-ahead."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import numpy as np
import pytest

from app.api.routers.market import dividend_adjusted
from app.api.routers.watchlists import MAX_ITEMS
from app.api.routers.worlds import get_simulator
from app.api.state import AppContext
from app.core.caller import caller_id_var
from app.marketdata.service import MarketDataService
from app.marketdata.types import ActionData, BarData, ChartBars
from app.workbench.screen import SYNTHETIC_PROXIES
from tests.conftest import API, ApiClient
from tests.integration.api_sim.support import SYMBOL, create_world, step

MARKET = f"{API}/market"
WORLD_CLOSE = datetime(2023, 3, 1, 21, tzinfo=UTC)


def bar_dates(payload: dict[str, Any]) -> list[date]:
    return [datetime.fromtimestamp(bar["t"], UTC).date() for bar in payload["bars"]]


async def test_search_and_instrument_detail_follow_the_world(user_client: ApiClient) -> None:
    world = await create_world(user_client)
    params = {"world_id": world["id"]}

    hits = (await user_client.get(f"{MARKET}/search", params={"q": "syn", "limit": 3, **params})).json()
    assert len(hits) == 3 and all(hit["symbol"].startswith("SYN-") for hit in hits)
    assert {"symbol", "name", "exchange", "asset_class", "currency", "known"} <= set(hits[0])
    assert (await user_client.get(f"{MARKET}/search", params={"q": ""})).status_code == 422

    detail = (await user_client.get(f"{MARKET}/instruments/syn-alfa", params=params)).json()
    assert detail["symbol"] == SYMBOL and detail["synthetic"] and detail["world_id"] == world["id"]
    assert detail["coverage"]["last_date"] == "2023-03-01" and detail["coverage"]["bars"] > 250
    live = (await user_client.get(f"{MARKET}/instruments/{SYMBOL}")).json()
    assert live["world_id"] == 1 and live["coverage"]["last_date"] > "2023-03-01"

    outside = await user_client.get(f"{MARKET}/instruments/AAPL", params=params)
    assert outside.status_code == 404 and outside.json()["error"]["code"] == "unknown_symbol"


async def test_a_replay_shows_checked_bars_only(user_client: ApiClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def newest(*args: Any, **kwargs: Any) -> ChartBars:
        return ChartBars(BarData(SYMBOL), preliminary=True, loading=True)

    monkeypatch.setattr(MarketDataService, "chart_bars", newest)
    world = await create_world(user_client)
    params = {"symbol": SYMBOL, "preliminary": True}
    live = (await user_client.get(f"{MARKET}/bars", params=params)).json()
    assert live["preliminary"] and live["loading"] and live["bars"] == []
    # Not in a replay, not on request for dividend-adjusted bars or a window, and not without asking for it.
    for other in ({"world_id": world["id"]}, {"basis": "total"}, {"start": "2023-01-03"}, {"preliminary": False}):
        body = (await user_client.get(f"{MARKET}/bars", params={**params, **other})).json()
        assert not body["preliminary"] and not body["loading"] and len(body["bars"]) > 20


async def test_quotes_report_missing_symbols_and_cap_the_request(user_client: ApiClient) -> None:
    world = await create_world(user_client)
    params = {"symbols": "syn-alfa, AAPL,SYN-MKTX,syn-alfa", "world_id": world["id"]}

    body = (await user_client.get(f"{MARKET}/quotes", params=params)).json()
    assert [quote["symbol"] for quote in body["quotes"]] == [SYMBOL, "SYN-MKTX"] and body["missing"] == ["AAPL"]
    quote = body["quotes"][0]
    assert (
        quote["ts"] == "2023-03-01T21:00:00Z" and quote["market_state"] == "closed" and quote["source"] == "synthetic"
    )
    assert isinstance(quote["price"], float) and quote["bid"] is None

    too_many = ",".join(f"SYN-{index:04d}" for index in range(51))
    rejected = await user_client.get(f"{MARKET}/quotes", params={"symbols": too_many})
    assert rejected.status_code == 422 and rejected.json()["error"]["code"] == "too_many_symbols"
    empty = await user_client.get(f"{MARKET}/quotes", params={"symbols": " , "})
    assert empty.status_code == 422 and empty.json()["error"]["code"] == "invalid_symbols"


async def test_live_quotes_register_the_callers_interest(user_client: ApiClient, context: AppContext) -> None:
    world = await create_world(user_client)
    watched: list[tuple[list[str], int]] = []
    live = get_simulator(context).live
    original = live.watch

    def record(symbols: Any, *, user_id: int) -> Any:
        watched.append((list(symbols), user_id))
        return original(symbols, user_id=user_id)

    live.watch = record
    try:
        await user_client.get(f"{MARKET}/quotes", params={"symbols": SYMBOL, "world_id": world["id"]})
        assert watched == []
        body = (await user_client.get(f"{MARKET}/quotes", params={"symbols": "syn-mktx,SYN-ALFA"})).json()
    finally:
        live.watch = original
    assert body["world_id"] == 1 and len(body["quotes"]) == 2
    assert watched == [([SYMBOL, "SYN-MKTX"], user_client.user["id"])]


async def test_searches_and_lookups_wait_in_the_line_of_the_signed_in_user(
    user_client: ApiClient, other_client: ApiClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The market data service lets the users take turns, so it must know whose request it handles."""
    seen: list[int | None] = []
    market_data = get_simulator(context).market_data
    search, resolve = market_data.search, market_data.resolve

    async def spy_search(query: str, *, limit: int = 12) -> Any:
        seen.append(caller_id_var.get())
        return await search(query, limit=limit)

    async def spy_resolve(symbol: str) -> Any:
        seen.append(caller_id_var.get())
        return await resolve(symbol)

    monkeypatch.setattr(market_data, "search", spy_search)
    monkeypatch.setattr(market_data, "resolve", spy_resolve)
    for signed_in in (user_client, other_client):
        seen.clear()
        await signed_in.get(f"{MARKET}/search", params={"q": "syn"})
        await signed_in.get(f"{MARKET}/instruments/{SYMBOL}")
        assert len(seen) >= 2 and set(seen) == {signed_in.user["id"]}


async def test_market_reads_in_a_replay_world_never_look_ahead(user_client: ApiClient) -> None:
    world = await create_world(user_client)
    params = {"symbol": SYMBOL, "world_id": world["id"]}

    asked_beyond = (await user_client.get(f"{MARKET}/bars", params={**params, "end": "2023-04-20", "limit": 5})).json()
    assert bar_dates(asked_beyond)[-1] == date(2023, 3, 1) and len(asked_beyond["bars"]) == 5
    future_only = (await user_client.get(f"{MARKET}/bars", params={**params, "start": "2023-03-02"})).json()
    assert future_only["bars"] == []
    live_bars = (await user_client.get(f"{MARKET}/bars", params={"symbol": SYMBOL, "limit": 5})).json()
    assert bar_dates(live_bars)[-1] > date(2023, 4, 28)

    overlay = {"name": "fast", "expr": "sma(close, 3)"}
    indicators = (
        await user_client.post(
            f"{MARKET}/indicators",
            json={
                "symbol": SYMBOL,
                "world_id": world["id"],
                "end": "2023-04-20",
                "limit": 10,
                "expressions": [overlay],
            },
        )
    ).json()
    assert datetime.fromtimestamp(indicators["t"][-1], UTC).date() == date(2023, 3, 1)
    closes = [bar["c"] for bar in asked_beyond["bars"]]
    assert abs(indicators["series"][0]["values"][-1] - sum(closes[-3:]) / 3) < 1e-9

    quote = (await user_client.get(f"{MARKET}/quotes", params={"symbols": SYMBOL, "world_id": world["id"]})).json()
    assert quote["quotes"][0]["price"] == closes[-1]
    assert datetime.fromisoformat(quote["quotes"][0]["ts"]) <= WORLD_CLOSE
    clock = (await user_client.get(f"{MARKET}/clock", params={"world_id": world["id"]})).json()
    assert (clock["kind"], clock["now_ts"], clock["last_session"]) == ("replay", "2023-03-01T21:00:00Z", "2023-03-01")
    assert clock["next_open_ts"] == "2023-03-02T14:30:00Z" and clock["status"] == "paused"
    assert (await user_client.get(f"{MARKET}/news", params={"world_id": world["id"]})).json() == []
    fundamentals = (await user_client.get(f"{MARKET}/fundamentals/{SYMBOL}", params={"world_id": world["id"]})).json()
    assert fundamentals["financials"] == {} and fundamentals["withheld"]
    assert "beta" not in fundamentals["profile"]

    await step(user_client, world["id"])
    after = (await user_client.get(f"{MARKET}/bars", params={**params, "limit": 2})).json()
    assert bar_dates(after) == [date(2023, 3, 1), date(2023, 3, 2)]
    assert after["bars"][0]["c"] == closes[-1]


async def test_bars_validate_their_window_and_basis(user_client: ApiClient) -> None:
    world = await create_world(user_client)
    params = {"symbol": SYMBOL, "world_id": world["id"], "limit": 30}

    split = (await user_client.get(f"{MARKET}/bars", params=params)).json()
    total = (await user_client.get(f"{MARKET}/bars", params={**params, "basis": "total"})).json()
    assert (split["basis"], total["basis"]) == ("split", "total") and len(total["bars"]) == 30
    assert total["bars"][-1] == split["bars"][-1]
    assert all(adjusted["c"] <= raw["c"] for adjusted, raw in zip(total["bars"], split["bars"], strict=True))
    assert split["bars"] == sorted(split["bars"], key=lambda bar: bar["t"])

    for bad in ({"timeframe": "1h"}, {"basis": "raw"}, {"limit": 0}):
        assert (await user_client.get(f"{MARKET}/bars", params={**params, **bad})).status_code == 422
    reversed_range = await user_client.get(
        f"{MARKET}/bars", params={**params, "start": "2023-02-01", "end": "2023-01-01"}
    )
    assert reversed_range.status_code == 422


def test_dividend_adjustment_scales_the_bars_before_the_ex_date() -> None:
    days = [date(2024, 1, day) for day in (2, 3, 4, 5)]
    ts = np.asarray([int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp()) for d in days], dtype=np.int64)
    close = np.asarray([100.0, 100.0, 98.0, 99.0])
    bars = BarData(symbol="XYZ", timeframe="1d", ts=ts, open=close, high=close, low=close, close=close, volume=close)
    dividend = ActionData(symbol="XYZ", ex_date=days[2], kind="dividend", value=2.0)

    adjusted = dividend_adjusted(bars, [dividend])

    assert adjusted.close.tolist() == [98.0, 98.0, 98.0, 99.0]
    assert adjusted.volume.tolist() == close.tolist()
    before_history = ActionData(symbol="XYZ", ex_date=date(2023, 12, 1), kind="dividend", value=2.0)
    assert dividend_adjusted(bars, [before_history]).close.tolist() == close.tolist()
    # An announced dividend (the live world knows ex-dates of the next weeks) is not in any price yet.
    announced = ActionData(symbol="XYZ", ex_date=date(2024, 2, 1), kind="dividend", value=2.0)
    assert dividend_adjusted(bars, [announced]).close.tolist() == close.tolist()


async def test_indicators_report_errors_per_expression(user_client: ApiClient) -> None:
    world = await create_world(user_client)
    expressions = [
        {"name": "trend", "expr": "sma(close, n)"},
        {"name": "broken", "expr": "sma(close"},
        {"name": "signal", "expr": "close > sma(close, 3)"},
        {"name": "unknown", "expr": "nope(close)"},
    ]
    request = {"symbol": SYMBOL, "world_id": world["id"], "limit": 4, "expressions": expressions, "params": {"n": 5}}

    response = await user_client.post(f"{MARKET}/indicators", json=request)
    assert response.status_code == 200, response.text
    body = response.json()
    trend, broken, signal, unknown = body["series"]
    assert len(body["t"]) == 4 and body["symbol"] == SYMBOL
    assert trend["ok"] and trend["type"] == "series" and trend["warmup"] == 4 and len(trend["values"]) == 4
    assert all(isinstance(value, float) for value in trend["values"])
    assert not broken["ok"] and broken["values"] is None and isinstance(broken["error"]["position"], int)
    assert signal["ok"] and signal["type"] == "bool" and set(signal["values"]) <= {0.0, 1.0}
    assert not unknown["ok"] and "nope" in unknown["error"]["message"]

    nine = [{"name": f"e{index}", "expr": "close"} for index in range(9)]
    assert (await user_client.post(f"{MARKET}/indicators", json={**request, "expressions": nine})).status_code == 422
    assert (await user_client.post(f"{MARKET}/indicators", json={**request, "expressions": []})).status_code == 422


async def test_symbols_are_appended_to_what_the_watchlist_holds_by_then(
    user_client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    lists = f"{API}/watchlists"
    tech = (await user_client.post(lists, json={"name": "Tech", "symbols": [SYMBOL]})).json()
    items = f"{lists}/{tech['id']}/items"
    # Added by another tab after this one loaded the list.
    assert (await user_client.put(f"{items}/SYN-MKTX")).status_code == 200

    added = await user_client.post(items, json={"symbols": ["syn-byte", SYMBOL, "SYN-COIN", "SYN-BYTE"]})
    assert added.status_code == 200, added.text
    assert [item["symbol"] for item in added.json()["items"]] == [SYMBOL, "SYN-MKTX", "SYN-BYTE", "SYN-COIN"]
    assert [item["position"] for item in added.json()["items"]] == [0, 1, 2, 3]

    monkeypatch.setattr("app.api.routers.watchlists.MAX_ITEMS", 5)
    full = await user_client.post(items, json={"symbols": ["SYN-GRID", "SYN-HALO"]})
    assert full.status_code == 409 and full.json()["error"]["code"] == "watchlist_full"
    unknown = await user_client.post(items, json={"symbols": ["SYN-GRID", "??"]})
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "unknown_symbol"
    [listed] = (await user_client.get(lists)).json()["items"]
    assert len(listed["items"]) == 4
    assert (await user_client.post(items, json={"symbols": []})).status_code == 422


async def test_a_watchlist_is_created_with_as_many_symbols_as_it_holds(user_client: ApiClient) -> None:
    symbols = [SYMBOL] * 101  # the number of texts counts here, not that of different instruments
    created = await user_client.post(f"{API}/watchlists", json={"name": "Screen", "symbols": symbols})
    assert created.status_code == 201 and len(created.json()["items"]) == 1, created.text
    refused = await user_client.post(f"{API}/watchlists", json={"name": "More", "symbols": [SYMBOL] * (MAX_ITEMS + 1)})
    assert refused.status_code == 422


async def test_watchlists_crud_and_overview_movers(user_client: ApiClient) -> None:
    lists = f"{API}/watchlists"
    created = await user_client.post(lists, json={"name": " Tech ", "symbols": ["syn-alfa", "SYN-MKTX"]})
    assert created.status_code == 201, created.text
    tech = created.json()
    assert tech["name"] == "Tech" and [item["symbol"] for item in tech["items"]] == [SYMBOL, "SYN-MKTX"]
    assert tech["items"][0]["name"] and tech["items"][0]["added_at"].endswith("Z")

    duplicate = await user_client.post(lists, json={"name": "Tech"})
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "already_exists"
    unknown = await user_client.post(lists, json={"name": "Other", "symbols": ["??"]})
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "unknown_symbol"
    second = (await user_client.post(lists, json={"name": "Second"})).json()

    added = await user_client.put(f"{lists}/{tech['id']}/items/syn-byte")
    assert added.status_code == 200 and [item["symbol"] for item in added.json()["items"]][-1] == "SYN-BYTE"
    again = await user_client.put(f"{lists}/{tech['id']}/items/SYN-BYTE")
    assert len(again.json()["items"]) == 3
    removed = await user_client.delete(f"{lists}/{tech['id']}/items/SYN-MKTX")
    assert [item["symbol"] for item in removed.json()["items"]] == [SYMBOL, "SYN-BYTE"]
    absent = await user_client.delete(f"{lists}/{tech['id']}/items/SYN-MKTX")
    assert absent.status_code == 404 and absent.json()["error"]["code"] == "watchlist_item_not_found"

    reordered = await user_client.patch(
        f"{lists}/{tech['id']}", json={"name": "Core", "symbols": ["SYN-BYTE", "SYN-ALFA"], "position": 1}
    )
    assert reordered.status_code == 200, reordered.text
    assert [item["symbol"] for item in reordered.json()["items"]] == ["SYN-BYTE", SYMBOL]
    listed = (await user_client.get(lists)).json()["items"]
    assert [(row["name"], row["position"]) for row in listed] == [("Second", 0), ("Core", 1)]
    taken = await user_client.patch(f"{lists}/{second['id']}", json={"name": "Core"})
    assert taken.status_code == 409

    # Nobody has asked for one of these symbols yet: generated prices are there at once.
    world = await create_world(user_client)
    overview = (await user_client.get(f"{MARKET}/overview", params={"world_id": world["id"]})).json()
    assert overview["now_ts"] == "2023-03-01T21:00:00Z"
    assert [mover["symbol"] for mover in overview["indices"]] == [symbol for symbol, _ in SYNTHETIC_PROXIES]
    movers = overview["watchlist"]
    assert {mover["symbol"] for mover in movers} == {"SYN-BYTE", SYMBOL}
    assert abs(movers[0]["change_pct"]) >= abs(movers[1]["change_pct"])

    deleted = await user_client.delete(f"{lists}/{second['id']}")
    assert deleted.status_code == 200
    assert [row["name"] for row in (await user_client.get(lists)).json()["items"]] == ["Core"]


async def test_the_overview_of_a_replay_world_of_stand_ins_shows_the_indices_at_once(user_client: ApiClient) -> None:
    created = await user_client.post(f"{API}/watchlists", json={"name": "Mine", "symbols": ["AAPL", "SPY"]})
    assert created.status_code == 201, created.text
    world = await create_world(user_client, data_mode="market")
    overview = (await user_client.get(f"{MARKET}/overview", params={"world_id": world["id"]})).json()
    assert {mover["symbol"] for mover in overview["indices"]} >= {"^SPX", "SPY", "BTC-USD"}
    # A watchlist may hold hundreds of stand-ins: it shows those that somebody has used.
    assert [mover["symbol"] for mover in overview["watchlist"]] == ["SPY"]


async def test_the_overview_says_what_is_still_being_loaded(
    user_client: ApiClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready = (await user_client.get(f"{MARKET}/overview")).json()
    assert ready["loading"] == 0
    asked: list[tuple[set[str], bool]] = []

    def loading(symbols: Any, *, history: bool = False) -> set[str]:
        asked.append((set(symbols), history))
        return {"^SPX", "BTC-USD"}

    monkeypatch.setattr(context.market_data, "loading", loading)
    assert (await user_client.get(f"{MARKET}/overview")).json()["loading"] == 2
    assert asked[0][0] >= {"^SPX", "^DJI", "^IXIC", "SPY", "BTC-USD"} and asked[0][1] is False
    world = await create_world(user_client)
    await user_client.get(f"{MARKET}/overview", params={"world_id": world["id"]})
    shown, history = asked[1]
    assert "SYN-MKTX" in shown and "SPY" not in shown and history  # a replay world shows stored sessions


async def test_the_page_of_an_instrument_names_what_no_source_offers(
    user_client: ApiClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"{MARKET}/fundamentals"
    assert (await user_client.get(f"{url}/AAPL")).json()["missing"] == []  # generated data has nothing more to say
    figures = {"market_cap": 5e12, "pe_ratio": 40.0, "source": "tencent", "as_of": "2026-12-18T21:00:00+00:00"}

    async def profile(symbol: str) -> dict[str, Any]:
        return figures

    async def financials(symbol: str) -> dict[str, Any]:
        return {}

    market_data = context.market_data
    monkeypatch.setattr(market_data, "_mode", "live")
    monkeypatch.setattr(market_data, "profile", profile)
    monkeypatch.setattr(market_data, "financials", financials)
    monkeypatch.setattr(market_data, "has_news_source", lambda instrument: False)
    stock = (await user_client.get(f"{url}/AAPL")).json()
    assert stock["missing"] == ["sector", "description", "statements", "headlines"]
    assert stock["profile"]["source"] == "tencent" and stock["withheld"] == []
    assert (await user_client.get(f"{url}/SPY")).json()["missing"] == ["description", "headlines"]

    figures.update(sector="Technology", description="Makes phones.")
    monkeypatch.setattr(market_data, "has_news_source", lambda instrument: True)
    assert (await user_client.get(f"{url}/AAPL")).json()["missing"] == ["statements"]

"""Worlds, accounts and trading over HTTP, in a replay world on generated market data."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

import pytest

from tests.conftest import API, ApiClient
from tests.integration.api_sim.support import (
    SYMBOL,
    create_account,
    create_competition,
    create_world,
    replay_account,
    step,
    submit,
)

D = Decimal
DECIMAL_TEXT = re.compile(r"^-?\d+(\.\d+)?$")


def assert_decimal_strings(payload: dict[str, Any], *fields: str) -> None:
    for name in fields:
        value = payload[name]
        assert isinstance(value, str) and DECIMAL_TEXT.fullmatch(value), f"{name} = {value!r} is not a decimal string"


async def test_what_an_account_starts_with_can_be_read_before_it_is_made(
    admin_client: ApiClient, user_client: ApiClient
) -> None:
    async def announced() -> str:
        default: str = (await user_client.get(f"{API}/meta")).json()["default_starting_cash"]
        return default

    assert await announced() == "100000"
    changed = await admin_client.patch(f"{API}/admin/settings", json={"default_starting_cash": "250000.5"})
    assert changed.status_code == 200, changed.text

    account = await create_account(user_client, starting_cash=None)
    competition = await create_competition(user_client, starting_cash=None)
    assert D(await announced()) == D(account["cash"]) == D(competition["rules"]["starting_cash"]) == D("250000.50")


async def test_a_full_trading_session_in_a_replay_world(user_client: ApiClient) -> None:
    worlds = (await user_client.get(f"{API}/worlds")).json()["items"]
    assert [(world["id"], world["kind"], world["owned"]) for world in worlds] == [(1, "live", False)]
    scenarios = (await user_client.get(f"{API}/worlds/scenarios")).json()
    assert scenarios and {"key", "name", "start", "end", "description"} <= set(scenarios[0])

    world = await create_world(user_client)
    assert world["kind"] == "replay" and world["owned"] and world["status"] == "paused"
    assert (
        world["last_session"] == "2023-03-01"
        and world["now_ts"].startswith("2023-03-01T")
        and world["now_ts"][-1] == "Z"
    )
    account = await create_account(user_client, world["id"])
    account_id = account["id"]
    assert account["world_kind"] == "replay" and account["positions"] == [] and account["cash"] == "100000.00"
    assert_decimal_strings(account, "cash", "equity", "buying_power", "starting_cash", "net_pnl", "reserved")

    quotes = (await user_client.get(f"{API}/market/quotes", params={"symbols": SYMBOL, "world_id": world["id"]})).json()
    price = quotes["quotes"][0]["price"]
    assert isinstance(price, float) and price > 0

    order = {
        "symbol": "syn-alfa",
        "side": "buy",
        "qty": "10",
        "bracket": {"stop_loss": {"pct": "0.5"}, "take_profit": {"pct": "0.9"}},
    }
    preview = await user_client.post(f"{API}/accounts/{account_id}/orders/preview", json=order)
    assert preview.status_code == 200, preview.text
    estimate = preview.json()
    assert estimate["accepted"] and estimate["executes"] == "next_bar" and estimate["symbol"] == SYMBOL
    assert_decimal_strings(estimate, "ref_price", "est_qty", "est_notional", "est_cash_effect", "buying_power_after")
    assert D(estimate["buying_power_after"]) < D(estimate["buying_power_before"])
    assert (await user_client.get(f"{API}/accounts/{account_id}/orders")).json()["items"] == []

    submitted = await user_client.post(f"{API}/accounts/{account_id}/orders", json=order)
    assert submitted.status_code == 201, submitted.text
    parent = submitted.json()
    assert parent["status"] == "new" and parent["symbol"] == SYMBOL and parent["source"] == "user"
    assert parent["qty"] == "10" and parent["filled_qty"] == "0" and parent["avg_fill_price"] is None
    assert D(parent["ref_price"]) == D(str(price)).quantize(D(parent["ref_price"]))
    assert sorted((leg["type"], leg["status"], leg["side"]) for leg in parent["legs"]) == [
        ("limit", "held", "sell"),
        ("stop", "held", "sell"),
    ]

    stepped = await step(user_client, world["id"])
    assert stepped["steps"] == 1 and not stepped["finished"] and stepped["world"]["last_session"] == "2023-03-02"

    detail = (await user_client.get(f"{API}/accounts/{account_id}/orders/{parent['id']}")).json()
    assert detail["status"] == "filled" and detail["filled_qty"] == "10" and len(detail["fills"]) == 1
    assert {event["kind"] for event in detail["events"]} >= {"accepted", "fill"}
    assert {leg["status"] for leg in detail["legs"]} == {"new"}
    exit_order = (await user_client.get(f"{API}/accounts/{account_id}/orders/{detail['legs'][0]['id']}")).json()
    assert exit_order["events"][0]["data"]["parent"] == exit_order["parent_order_id"] == parent["id"]
    fill = detail["fills"][0]
    assert fill["market_ts"].startswith("2023-03-02") and D(fill["notional"]) == D(fill["qty"]) * D(fill["price"])
    assert_decimal_strings(fill, "qty", "price", "notional", "commission", "realized_pnl")

    fills = (await user_client.get(f"{API}/accounts/{account_id}/fills", params={"symbol": SYMBOL})).json()
    assert [row["id"] for row in fills["items"]] == [fill["id"]] and fills["next_cursor"] is None
    positions = (await user_client.get(f"{API}/accounts/{account_id}/positions")).json()
    assert [(row["symbol"], row["qty"]) for row in positions] == [(SYMBOL, "10")]
    assert_decimal_strings(positions[0], "cost_basis", "avg_cost", "mark", "market_value", "unrealized_pnl")

    ledger = (await user_client.get(f"{API}/accounts/{account_id}/ledger")).json()["items"]
    assert [row["kind"] for row in ledger] == ["trade", "deposit"]
    after_trade = (await user_client.get(f"{API}/accounts/{account_id}")).json()
    assert ledger[0]["balance_after"] == after_trade["cash"] == str(D("100000.00") - D(fill["notional"]))
    assert D(after_trade["equity"]) == D(after_trade["cash"]) + D(after_trade["long_value"])
    assert after_trade["open_orders"] == 2 and after_trade["positions_count"] == 1

    await step(user_client, world["id"], 3)
    equity = (await user_client.get(f"{API}/accounts/{account_id}/equity", params={"range": "all"})).json()
    assert [point["ts"][:10] for point in equity["points"]] == [
        "2023-03-01",
        "2023-03-02",
        "2023-03-03",
        "2023-03-06",
        "2023-03-07",
    ]
    assert all(isinstance(point["equity"], float) and point["kind"] == "eod" for point in equity["points"])

    performance = (await user_client.get(f"{API}/accounts/{account_id}/performance")).json()
    assert performance["metrics"]["periods"] == 4 and performance["benchmark"]["symbol"] == "SYN-MKTX"
    assert performance["metrics"]["max_drawdown"] <= 0 and len(performance["curve"]) == len(performance["timestamps"])
    assert performance["trades"]["open"] == 1 and performance["end_equity"] == equity["points"][-1]["equity"]

    closing = await user_client.post(f"{API}/accounts/{account_id}/positions/{SYMBOL}/close")
    assert closing.status_code == 201, closing.text
    assert closing.json()["side"] == "sell" and closing.json()["reduce_only"] and closing.json()["qty"] == "10"
    await step(user_client, world["id"])
    assert (await user_client.get(f"{API}/accounts/{account_id}/positions")).json() == []
    trades = (await user_client.get(f"{API}/accounts/{account_id}/trades")).json()["items"]
    assert len(trades) == 1 and not trades[0]["is_open"] and trades[0]["direction"] == "long"
    assert D(trades[0]["net_pnl"]) == D(trades[0]["realized_pnl"]) - D(trades[0]["fees"])
    final = (await user_client.get(f"{API}/accounts/{account_id}")).json()
    assert final["open_orders"] == 0 and D(final["cash"]) == D("100000.00") + D(trades[0]["realized_pnl"])


async def test_rejections_use_the_error_envelope_and_are_stored(user_client: ApiClient) -> None:
    _, account = await replay_account(user_client)
    orders = f"{API}/accounts/{account['id']}/orders"

    too_big = await user_client.post(orders, json={"symbol": SYMBOL, "side": "buy", "qty": "100000000"})
    assert too_big.status_code == 422
    error = too_big.json()["error"]
    assert error["code"] == "insufficient_buying_power" and error["details"]["reject_reason"] == error["code"]
    assert error["message"] and isinstance(error["details"]["order_id"], int)
    stored = (await user_client.get(f"{orders}/{error['details']['order_id']}")).json()
    assert stored["status"] == "rejected" and stored["reject_reason"] == "insufficient_buying_power"

    preview = await user_client.post(f"{orders}/preview", json={"symbol": SYMBOL, "side": "buy", "qty": "100000000"})
    assert preview.status_code == 200 and not preview.json()["accepted"]
    assert preview.json()["reject_reason"] == "insufficient_buying_power"

    short = await user_client.post(orders, json={"symbol": SYMBOL, "side": "sell", "qty": "1"})
    assert short.status_code == 422 and short.json()["error"]["code"] in {"insufficient_position", "shorting_disabled"}

    unknown = await user_client.post(orders, json={"symbol": "AAPL", "side": "buy", "qty": "1"})
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "unknown_symbol"

    malformed = await user_client.post(orders, json={"symbol": SYMBOL, "side": "buy", "qty": "-1", "extra": True})
    assert malformed.status_code == 422 and malformed.json()["error"]["code"] == "validation_failed"
    assert {item["field"] for item in malformed.json()["error"]["details"]["fields"]} == {"body.qty", "body.extra"}
    two_stops = {"stop_loss": {"pct": "0.1"}, "trailing_stop": {"percent": "0.1"}}
    bracket = await user_client.post(orders, json={"symbol": SYMBOL, "side": "buy", "qty": "1", "bracket": two_stops})
    assert bracket.status_code == 422

    no_position = await user_client.post(f"{API}/accounts/{account['id']}/positions/{SYMBOL}/close")
    assert no_position.status_code == 404 and no_position.json()["error"]["code"] == "position_not_found"
    overdraw = await user_client.post(
        f"{API}/accounts/{account['id']}/cash", json={"action": "withdraw", "amount": "100000000"}
    )
    assert overdraw.status_code == 422 and overdraw.json()["error"]["code"] == "insufficient_funds"


async def test_idempotent_submission_replace_and_cancel(user_client: ApiClient) -> None:
    _, account = await replay_account(user_client)
    orders = f"{API}/accounts/{account['id']}/orders"
    body = {"symbol": SYMBOL, "side": "buy", "type": "limit", "qty": "5", "limit_price": "1.00", "tif": "gtc"}

    first = await user_client.post(orders, json={**body, "client_order_id": "abc-1"})
    again = await user_client.post(orders, json={**body, "client_order_id": "abc-1"})
    assert (first.status_code, again.status_code) == (201, 200) and first.json()["id"] == again.json()["id"]
    order_id = first.json()["id"]

    replaced = await user_client.patch(f"{orders}/{order_id}", json={"qty": "7", "limit_price": "1.25"})
    assert replaced.status_code == 200, replaced.text
    assert (replaced.json()["id"], replaced.json()["qty"], replaced.json()["limit_price"]) == (order_id, "7", "1.25")
    assert (await user_client.patch(f"{orders}/{order_id}", json={})).status_code == 422

    canceled = await user_client.delete(f"{orders}/{order_id}")
    assert canceled.status_code == 200 and canceled.json()["status"] == "canceled"
    twice = await user_client.delete(f"{orders}/{order_id}")
    assert twice.status_code == 409 and twice.json()["error"]["code"] == "order_not_open"

    for _ in range(3):
        await submit(user_client, account["id"], type="limit", limit_price="1.00", tif="gtc")
    assert len((await user_client.get(orders, params={"status": "open"})).json()["items"]) == 3
    swept = await user_client.delete(orders)
    assert swept.status_code == 200 and swept.json() == {"canceled": 3}
    assert (await user_client.get(orders, params={"status": "open"})).json()["items"] == []
    assert len((await user_client.get(orders, params={"status": "closed"})).json()["items"]) == 4


async def test_lists_are_paginated_newest_first(user_client: ApiClient) -> None:
    world, account = await replay_account(user_client)
    orders = f"{API}/accounts/{account['id']}/orders"
    created = [(await submit(user_client, account["id"], qty=str(qty)))["id"] for qty in range(1, 6)]

    seen: list[int] = []
    cursor: str | None = None
    for _ in range(3):
        params: dict[str, Any] = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        page = (await user_client.get(orders, params=params)).json()
        seen += [row["id"] for row in page["items"]]
        cursor = page["next_cursor"]
    assert seen == sorted(created, reverse=True) and cursor is None

    await step(user_client, world["id"])
    fills = f"{API}/accounts/{account['id']}/fills"
    first = (await user_client.get(fills, params={"limit": 3})).json()
    second = (await user_client.get(fills, params={"limit": 3, "cursor": first["next_cursor"]})).json()
    assert len(first["items"]) == 3 and len(second["items"]) == 2 and second["next_cursor"] is None
    ledger = (
        await user_client.get(f"{API}/accounts/{account['id']}/ledger", params={"limit": 4, "kind": "trade"})
    ).json()
    assert len(ledger["items"]) == 4 and ledger["next_cursor"] is not None

    assert (await user_client.get(orders, params={"limit": 500})).status_code == 422
    bad_cursor = await user_client.get(orders, params={"cursor": "not-a-cursor"})
    assert bad_cursor.status_code == 400 and bad_cursor.json()["error"]["code"] == "invalid_cursor"


async def test_account_lifecycle_cash_reset_and_close(user_client: ApiClient) -> None:
    world, account = await replay_account(user_client)
    base = f"{API}/accounts/{account['id']}"

    funded = await user_client.post(f"{base}/cash", json={"action": "deposit", "amount": "2500.50", "memo": "top up"})
    assert (
        funded.status_code == 200
        and funded.json()["cash"] == "102500.50"
        and funded.json()["net_deposits"] == "102500.50"
    )
    renamed = await user_client.patch(base, json={"name": "Renamed", "settings": {"allow_fractional": False}})
    assert renamed.json()["name"] == "Renamed" and renamed.json()["settings"]["allow_fractional"] is False
    public = await user_client.patch(base, json={"is_public": True})
    assert public.status_code == 422 and public.json()["error"]["code"] == "invalid_visibility"

    await submit(user_client, account["id"])
    await step(user_client, world["id"])
    reset = await user_client.post(f"{base}/reset", json={"starting_cash": "5000"})
    assert reset.status_code == 200, reset.text
    assert (reset.json()["cash"], reset.json()["reset_count"], reset.json()["positions"]) == ("5000.00", 1, [])
    assert (await user_client.get(f"{base}/fills")).json()["items"] == []

    listed = (await user_client.get(f"{API}/accounts", params={"world_id": world["id"]})).json()["items"]
    assert [row["id"] for row in listed] == [account["id"]] and "positions" not in listed[0]
    closed = await user_client.delete(base)
    assert closed.status_code == 200 and closed.json()["status"] == "closed"
    assert (await user_client.get(f"{API}/accounts")).json()["items"] == []
    assert len((await user_client.get(f"{API}/accounts", params={"include_closed": True})).json()["items"]) == 1


async def test_world_controls(user_client: ApiClient) -> None:
    world = await create_world(user_client, end="2023-03-06")
    base = f"{API}/worlds/{world['id']}"

    updated = await user_client.patch(base, json={"name": "Sprint", "speed": 5})
    assert updated.status_code == 200 and (updated.json()["name"], updated.json()["speed"]) == ("Sprint", 5.0)
    finished = await step(user_client, world["id"], 10)
    assert finished["steps"] == 3 and finished["finished"] and finished["world"]["status"] == "finished"
    again = await user_client.post(f"{base}/step")
    assert again.status_code == 409 and again.json()["error"]["code"] == "world_finished"

    extended = await user_client.patch(base, json={"end": None})
    assert extended.json()["end"] is None and extended.json()["status"] == "paused"
    running = await user_client.post(f"{base}/run-to", json={"date": "2023-03-10"})
    assert running.status_code == 200, running.text
    paused = await user_client.post(f"{base}/pause")
    assert paused.status_code == 200 and paused.json()["status"] == "paused"
    assert "2023-03-06" <= paused.json()["last_session"] <= "2023-03-10"

    live = await user_client.post(f"{API}/worlds/1/step")
    assert live.status_code == 403 and live.json()["error"]["code"] == "live_world"
    invalid = await user_client.post(f"{API}/worlds", json={"data_mode": "synthetic"})
    assert invalid.status_code == 422 and invalid.json()["error"]["code"] == "invalid_start"
    deleted = await user_client.delete(base)
    assert deleted.status_code == 200 and (await user_client.get(base)).status_code == 404


async def test_remarks_in_the_preview_until_the_user_switches_them_off(user_client: ApiClient) -> None:
    _, account = await replay_account(user_client)
    path = f"{API}/accounts/{account['id']}"
    body = {"symbol": SYMBOL, "side": "buy", "notional": "50000"}

    async def remarks() -> list[dict[str, Any]]:
        response = await user_client.post(f"{path}/orders/preview", json=body)
        assert response.status_code == 200 and response.json()["position_limit"] is None, response.text
        found: list[dict[str, Any]] = response.json()["remarks"]
        return found

    [remark] = await remarks()
    assert (remark["kind"], remark["symbol"], remark["threshold"]) == ("concentration", SYMBOL, 0.2)
    assert remark["share"] == pytest.approx(0.5, abs=1e-6)
    for value, expected in ((False, 0), (None, 1)):
        stored = await user_client.patch(f"{API}/auth/me", json={"settings": {"order_remarks": value}})
        assert stored.status_code == 200
        assert len(await remarks()) == expected

    habits = (await user_client.get(f"{path}/habits")).json()
    assert (habits["minimum"], habits["closed"], habits["largest"], habits["turnover"]) == (20, 0, None, None)
    assert habits["complete"] and habits["since_ts"] is None and habits["traded_value"] == "0"

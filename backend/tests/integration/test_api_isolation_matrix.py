"""Tenant isolation, authentication, CSRF and token scopes over EVERY route of the OpenAPI document.

The tables below are complete by construction: a new route, path parameter, id-like query parameter or
id-like body field that no table mentions fails the test that needs it, so none can be forgotten.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

import pytest
from fastapi import FastAPI
from sqlalchemy import Table, select

from app.ai.trial_figures import RepetitionFigures
from app.api.state import AppContext
from app.core.clock import utcnow
from app.db.base import Base
from app.db.models import (
    Agent,
    AgentMemory,
    AgentRun,
    AgentTrial,
    AgentTrialRepetition,
    Analysis,
    ApiToken,
    AuthSession,
    Backtest,
    ChatMessage,
    ChatThread,
    Deployment,
    DeploymentRun,
    Instrument,
    Job,
    LLMProvider,
    LLMUsage,
    Optimization,
    Strategy,
    StrategyVersion,
    TradeProposal,
)
from tests.conftest import API, PASSWORD, ApiClient
from tests.integration.api_quant.quant_support import ALWAYS_LONG, BACKTEST_CONFIG
from tests.integration.api_sim.support import SYMBOL, create_competition, join, replay_account, submit

ClientFactory = Callable[..., Awaitable[ApiClient]]
Route = tuple[str, str]

#: An id no row has.
ABSENT = 987_654_321
ORDER = {"symbol": SYMBOL, "side": "buy", "qty": "1"}
AGENT_CONFIG = {"universe": {"symbols": [SYMBOL]}}
PROBE = {"protocol": "openai", "base_url": "https://llm.example.com/v1", "model": "m"}

# --- tables ------------------------------------------------------------------------------------------

#: Path parameters that name shared reference data, not somebody's row.
SHARED_PATH_PARAMETERS = {"symbol", "name", "number"}

TRIAL = {"start": "2023-03-01", "sessions": 5, "repetitions": 2}

#: A valid body for each route with an owned id in the path, so that ownership and nothing else decides.
BODIES: dict[Route, dict[str, Any]] = {
    ("PATCH", "/worlds/{world_id}"): {"name": "Taken"},
    ("POST", "/worlds/{world_id}/run-to"): {"date": "2023-03-10"},
    ("PATCH", "/accounts/{account_id}"): {"name": "Taken", "is_public": True},
    ("POST", "/accounts/{account_id}/cash"): {"action": "withdraw", "amount": "1"},
    ("POST", "/accounts/{account_id}/orders/preview"): ORDER,
    ("POST", "/accounts/{account_id}/orders"): ORDER,
    ("PATCH", "/accounts/{account_id}/orders/{order_id}"): {"qty": "2"},
    ("PATCH", "/competitions/{competition_id}"): {"name": "Taken"},
    ("PATCH", "/watchlists/{watchlist_id}"): {"name": "Taken"},
    ("POST", "/watchlists/{watchlist_id}/items"): {"symbols": [SYMBOL]},
    ("PATCH", "/strategies/{strategy_id}"): {"name": "Taken", "visibility": "public"},
    ("PATCH", "/deployments/{deployment_id}"): {"status": "stopped"},
    ("PATCH", "/llm/providers/{provider_id}"): {"name": "Taken"},
    ("PATCH", "/chat/threads/{thread_id}"): {"title": "Taken"},
    ("POST", "/chat/threads/{thread_id}/messages"): {"text": "Show the portfolio"},
    ("PATCH", "/agents/{agent_id}"): {"name": "Taken"},
    ("POST", "/agents/{agent_id}/trials/plan"): TRIAL,
    ("POST", "/agents/{agent_id}/trials"): TRIAL,
}


@dataclass(frozen=True)
class Reference:
    """An owned id that a request carries in its query or body."""

    #: The path parameter naming the same kind of resource.
    kind: str
    #: Builds the request for an id: query parameters or JSON body.
    build: Callable[[int], dict[str, Any]]
    #: ``not_found``: the id must resolve to a row of the caller. ``empty``: a list filter that matches
    #: nothing. ``opaque``: only stored, compared or ignored; a foreign id must be treated like an absent one.
    outcome: str = "not_found"
    #: What an ``empty`` answer holds: the field and its value.
    nothing: tuple[str, Any] = ("items", [])


def _query(parameter: str, /, **others: Any) -> Callable[[int], dict[str, Any]]:
    return lambda value: {parameter: value, **others}


#: Every id-like query parameter and body field: ``(route, field)``.
REFERENCES: dict[tuple[Route, str], Reference] = {
    (("GET", "/market/search"), "world_id"): Reference("world_id", _query("world_id", q="syn")),
    (("GET", "/market/instruments/{symbol}"), "world_id"): Reference("world_id", _query("world_id")),
    (("GET", "/market/quotes"), "world_id"): Reference("world_id", _query("world_id", symbols=SYMBOL)),
    (("GET", "/market/bars"), "world_id"): Reference("world_id", _query("world_id", symbol=SYMBOL)),
    (("GET", "/market/news"), "world_id"): Reference("world_id", _query("world_id")),
    (("GET", "/market/fundamentals/{symbol}"), "world_id"): Reference("world_id", _query("world_id")),
    (("GET", "/market/overview"), "world_id"): Reference("world_id", _query("world_id")),
    (("GET", "/market/clock"), "world_id"): Reference("world_id", _query("world_id")),
    (("POST", "/market/indicators"), "world_id"): Reference(
        "world_id", _query("world_id", symbol=SYMBOL, expressions=[{"name": "c", "expr": "close"}])
    ),
    (("POST", "/market/screen"), "world_id"): Reference(
        "world_id", _query("world_id", universe={"kind": "symbols", "symbols": [SYMBOL]}, rank="close")
    ),
    (("POST", "/market/screen"), "universe.watchlist_id"): Reference(
        "watchlist_id", lambda value: {"universe": {"kind": "watchlist", "watchlist_id": value}, "rank": "close"}
    ),
    (("GET", "/accounts"), "world_id"): Reference("world_id", _query("world_id"), "empty"),
    (("POST", "/accounts"), "world_id"): Reference("world_id", _query("world_id", name="Squat")),
    (("GET", "/backtests"), "strategy_id"): Reference("strategy_id", _query("strategy_id"), "empty"),
    (("POST", "/backtests"), "strategy_id"): Reference("strategy_id", _query("strategy_id", config=BACKTEST_CONFIG)),
    (("GET", "/optimizations"), "strategy_id"): Reference("strategy_id", _query("strategy_id"), "empty"),
    (("POST", "/optimizations"), "strategy_id"): Reference(
        "strategy_id", _query("strategy_id", config={"backtest": BACKTEST_CONFIG, "max_trials": 2})
    ),
    (("POST", "/optimizations/plan"), "strategy_id"): Reference(
        "strategy_id",
        _query(
            "strategy_id",
            config={"backtest": BACKTEST_CONFIG, "walk_forward": {"train_bars": 60, "test_bars": 20}},
        ),
    ),
    (("GET", "/deployments"), "account_id"): Reference("account_id", _query("account_id"), "empty"),
    (("POST", "/deployments"), "account_id"): Reference("account_id", _query("account_id", name="Bot")),
    (("POST", "/deployments"), "strategy_id"): Reference("strategy_id", _query("strategy_id", name="Bot")),
    (("POST", "/llm/providers/probe"), "provider_id"): Reference("provider_id", _query("provider_id", **PROBE)),
    (("POST", "/ai/strategy"), "provider_id"): Reference("provider_id", _query("provider_id", prompt="Buy dips")),
    (("POST", "/ai/analyses"), "provider_id"): Reference("provider_id", _query("provider_id", symbol=SYMBOL)),
    (("POST", "/ai/analyses"), "world_id"): Reference("world_id", _query("world_id", symbol=SYMBOL)),
    (("GET", "/ai/analyses/scorecard"), "world_id"): Reference(
        "world_id", _query("world_id"), "empty", ("analyses", 0)
    ),
    (("POST", "/chat/threads"), "provider_id"): Reference("provider_id", _query("provider_id")),
    (("PATCH", "/chat/threads/{thread_id}"), "provider_id"): Reference("provider_id", _query("provider_id")),
    (("GET", "/proposals"), "account_id"): Reference("account_id", _query("account_id", status="all"), "empty"),
    (("GET", "/proposals"), "source_id"): Reference(
        "thread_id", lambda value: {"source_id": f"thread:{value}", "status": "all"}, "empty"
    ),
    (("POST", "/agents"), "account_id"): Reference("account_id", _query("account_id", name="A", config=AGENT_CONFIG)),
    (("POST", "/agents"), "provider_id"): Reference(
        "provider_id", _query("provider_id", name="A", config=AGENT_CONFIG)
    ),
    (("PATCH", "/agents/{agent_id}"), "provider_id"): Reference("provider_id", _query("provider_id")),
    (("GET", "/agent-trials"), "agent_id"): Reference("agent_id", _query("agent_id"), "empty"),
    (("GET", "/agent-trials"), "comparable_to_id"): Reference("trial_id", _query("comparable_to_id")),
}
for _route in (("POST", "/agents/{agent_id}/trials/plan"), ("POST", "/agents/{agent_id}/trials")):
    REFERENCES[(_route, "strategy_id")] = Reference("strategy_id", _query("strategy_id", **TRIAL))
    REFERENCES[(_route, "same_market_as_id")] = Reference("trial_id", _query("same_market_as_id"))
for _route, _extra in (
    (("POST", "/chat/threads"), {}),
    (("PATCH", "/chat/threads/{thread_id}"), {}),
    (("POST", "/chat/threads/{thread_id}/messages"), {"text": "Show the portfolio"}),
):
    for _name in ("world_id", "account_id"):
        REFERENCES[(_route, f"context.{_name}")] = Reference(
            _name, lambda value, name=_name, extra=_extra: {"context": {name: value}, **extra}
        )
    # The strategy on screen is a number for the model; its tools load it through the owned loader.
    REFERENCES[(_route, "context.strategy_id")] = Reference(
        "strategy_id", lambda value, extra=_extra: {"context": {"strategy_id": value}, **extra}, "opaque"
    )

for _route, _extra in (
    (("POST", "/agents/{agent_id}/run"), {}),
    (("POST", "/agents/{agent_id}/trials/plan"), TRIAL),
    (("POST", "/agents/{agent_id}/trials"), TRIAL),
    (("POST", "/chat/threads/{thread_id}/messages"), {"text": "Show the portfolio"}),
):
    # The provider that the user was told of is only compared with the one that would answer.
    REFERENCES[(_route, "expected_provider_id")] = Reference(
        "provider_id", _query("expected_provider_id", **_extra), "opaque"
    )

#: Id-like names that are not references to somebody's row, or are covered by their own test.
NOT_REFERENCES = {
    (("POST", "/accounts/{account_id}/orders"), "client_order_id"),
    (("POST", "/accounts/{account_id}/orders/preview"), "client_order_id"),
    (("POST", "/notifications/read"), "ids"),  # test_notifications_of_another_user_cannot_be_marked_read
}

PUBLIC: set[Route] = {
    ("GET", "/health"),
    ("GET", "/meta"),
    ("POST", "/auth/register"),
    ("POST", "/auth/login"),
    ("POST", "/auth/logout"),
}

#: What a session can do, besides the public routes, before the user has replaced a temporary password.
OPEN_BEFORE_PASSWORD_CHANGE: set[Route] = {("GET", "/auth/me"), ("POST", "/auth/password")}

#: Unsafe routes that change nothing of the caller's: a ``read`` token may use them.
READ_ONLY_POSTS: set[Route] = {
    ("POST", "/accounts/{account_id}/orders/preview"),
    ("POST", "/agents/{agent_id}/trials/plan"),
    ("POST", "/market/indicators"),
    ("POST", "/market/screen"),
    ("POST", "/optimizations/plan"),
    ("POST", "/quant/validate"),
}

#: The scope an API token needs for the unsafe routes of a resource, by the first path segment.
WRITE_SCOPE = {
    "watchlists": "trade",
    "worlds": "trade",
    "accounts": "trade",
    "competitions": "trade",
    "strategies": "quant",
    "backtests": "quant",
    "optimizations": "quant",
    "deployments": "quant",
    "ai": "ai",
    "chat": "ai",
    "agents": "ai",
    "agent-trials": "ai",
}
WRITE_SCOPE_EXCEPTIONS: dict[Route, set[str]] = {
    ("POST", "/proposals/{proposal_id}/approve"): {"trade"},
    ("POST", "/proposals/{proposal_id}/reject"): {"ai"},
    ("POST", "/jobs/{job_id}/cancel"): {"quant", "ai"},  # either one
}
#: What places orders needs ``trade`` in addition to the scope of its resource.
ALSO_NEEDS_TRADE: set[Route] = {
    ("POST", "/deployments"),
    ("POST", "/deployments/{deployment_id}/run"),
    ("POST", "/agents/{agent_id}/trials"),
}


def session_only(method: str, path: str) -> bool:
    """Credentials, sessions, tokens, model keys and administration: never reachable with an API token."""
    if path.startswith("/admin/"):
        return True
    if path.startswith("/auth/"):
        return (method, path) != ("GET", "/auth/me")
    if path.startswith("/llm/"):
        return (method, path) != ("GET", "/llm/usage")
    return (method, path) == ("POST", "/notifications/read")


# --- the document -----------------------------------------------------------------------------------


def operations(app: FastAPI) -> Iterator[tuple[Route, dict[str, Any]]]:
    for path, item in app.openapi()["paths"].items():
        for method, operation in item.items():
            yield (method.upper(), path.removeprefix(API)), operation


def path_parameters(operation: dict[str, Any]) -> list[str]:
    return [item["name"] for item in operation.get("parameters", []) if item["in"] == "path"]


def _is_reference(name: str) -> bool:
    return name in {"id", "ids"} or name.endswith(("_id", "_ids"))


def _fields(schema: dict[str, Any], schemas: dict[str, Any], seen: tuple[str, ...] = ()) -> set[str]:
    """Dotted names of the id-like fields of a request body, through references, unions and lists."""
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return set() if name in seen else _fields(schemas[name], schemas, (*seen, name))
    found = {name for name in schema.get("properties", {}) if _is_reference(name)}
    for name, child in schema.get("properties", {}).items():
        found |= {f"{name}.{inner}" for inner in _fields(child, schemas, seen)}
    for keyword in ("anyOf", "oneOf", "allOf"):
        for child in schema.get(keyword, []):
            found |= _fields(child, schemas, seen)
    if "items" in schema:
        found |= _fields(schema["items"], schemas, seen)
    return found


def references(app: FastAPI) -> set[tuple[Route, str]]:
    """Every id-like query parameter and body field of the API (administration excepted)."""
    schemas = app.openapi()["components"]["schemas"]
    found: set[tuple[Route, str]] = set()
    for route, operation in operations(app):
        if route[1].startswith("/admin/"):
            continue
        for item in operation.get("parameters", []):
            if item["in"] != "path" and _is_reference(item["name"]):
                found.add((route, item["name"]))
        content = operation.get("requestBody", {}).get("content", {})
        for media in content.values():
            found |= {(route, name) for name in _fields(media["schema"], schemas)}
    return found


# --- the owner's rows -------------------------------------------------------------------------------


@dataclass
class Estate:
    """One user's rows of every kind, keyed by the path parameter that names them."""

    ids: dict[str, int] = field(default_factory=dict)


async def build_estate(client: ApiClient, context: AppContext) -> Estate:
    """At least one row of every tenant table for the user of ``client``."""
    user_id = int(client.user["id"])
    secret = f"Secret of {client.user['username']}"
    world, account = await replay_account(client)
    order = await submit(client, account["id"], type="limit", limit_price="1.00", tif="gtc")
    competition = await create_competition(client)
    await join(client, competition["id"])
    watchlist = (await client.post(f"{API}/watchlists", json={"name": "Mine", "symbols": [SYMBOL]})).json()
    token = (
        await client.post(f"{API}/auth/tokens", json={"current_password": client.password, "name": "script"})
    ).json()
    await context.identity.notify(user_id, "test", "Private")
    now = utcnow()
    async with context.db.write_session() as session:
        instrument_id = await session.scalar(select(Instrument.id).where(Instrument.symbol == SYMBOL))
        session_id = await session.scalar(select(AuthSession.id).where(AuthSession.user_id == user_id))
        strategy = Strategy(user_id=user_id, name=secret, spec=ALWAYS_LONG, tags=[])
        provider = LLMProvider(
            user_id=user_id, name="Mine", protocol="openai", base_url="https://llm.example.com/v1", default_model="m"
        )
        job = Job(kind="backtest", user_id=user_id, payload={}, status="done")
        thread = ChatThread(
            user_id=user_id, title=secret, context={"selection": {"world_id": 1}, "trade_permission": "none"}
        )
        session.add_all([strategy, provider, job, thread])
        await session.flush()
        run = {"user_id": user_id, "strategy_id": strategy.id, "spec": ALWAYS_LONG, "status": "done"}
        backtest = Backtest(**run, config=BACKTEST_CONFIG)
        optimization = Optimization(**run, config={"backtest": BACKTEST_CONFIG}, summary={"best_params": {}})
        deployment = Deployment(
            user_id=user_id,
            strategy_id=strategy.id,
            strategy_version=1,
            spec=ALWAYS_LONG,
            account_id=account["id"],
            name="Bot",
            status="paused",
        )
        agent = Agent(user_id=user_id, account_id=account["id"], name="Agent", config=AGENT_CONFIG)
        analysis = Analysis(
            user_id=user_id, instrument_id=instrument_id, symbol=SYMBOL, world_id=world["id"], as_of=now, status="done"
        )
        proposal = TradeProposal(
            user_id=user_id,
            account_id=account["id"],
            source_type="chat",
            source_id=f"thread:{thread.id}",
            orders=[{"action": "submit", **ORDER, "type": "market"}],
            expires_at=now + timedelta(hours=1),
        )
        session.add_all([backtest, optimization, deployment, agent, analysis, proposal])
        session.add(StrategyVersion(strategy_id=strategy.id, version=1, spec=ALWAYS_LONG))
        session.add(ChatMessage(thread_id=thread.id, seq=1, role="user", parts=[{"type": "text", "text": secret}]))
        session.add(LLMUsage(user_id=user_id, protocol="demo", model="demo", feature="chat", input_tokens=7))
        await session.flush()
        session.add(DeploymentRun(deployment_id=deployment.id, world_ts=now, status="done", started_at=now))
        agent_run = AgentRun(
            agent_id=agent.id,
            user_id=user_id,
            account_id=account["id"],
            trigger="manual",
            world_ts=now,
            status="done",
            started_at=now,
        )
        memory = AgentMemory(agent_id=agent.id, world_ts=now, content=secret)
        trial = AgentTrial(
            user_id=user_id,
            agent_id=agent.id,
            status="done",
            agent_name=secret,
            instructions=secret,
            provider_id=provider.id,
            config=AGENT_CONFIG,
            starting_cash=Decimal("10000.00"),
            market="history",
            start_ts=datetime(2023, 2, 28, tzinfo=UTC),
            end_ts=datetime(2023, 3, 1, tzinfo=UTC),
            sessions=1,
            decide_every=1,
            comparison_key=secret,
            repetitions=2,
        )
        session.add_all([agent_run, memory, trial])
        await session.flush()
        session.add(
            AgentTrialRepetition(
                trial_id=trial.id,
                number=1,
                figures=RepetitionFigures(0.0, 0.0, 0, 0, 0, 0.0, 0.0, 0.0, 10_000.0).to_dict(),
                curve=[1.0, 1.0],
                started_at=now,
                finished_at=now,
            )
        )
        await session.flush()
        assert session_id is not None
        ids = {
            "world_id": world["id"],
            "account_id": account["id"],
            "order_id": order["id"],
            "competition_id": competition["id"],
            "watchlist_id": watchlist["id"],
            "session_id": session_id,
            "token_id": token["id"],
            "job_id": job.id,
            "strategy_id": strategy.id,
            "backtest_id": backtest.id,
            "optimization_id": optimization.id,
            "deployment_id": deployment.id,
            "provider_id": provider.id,
            "analysis_id": analysis.id,
            "thread_id": thread.id,
            "proposal_id": proposal.id,
            "agent_id": agent.id,
            "run_id": agent_run.id,
            "memory_id": memory.id,
            "trial_id": trial.id,
        }
    return Estate(ids)


async def owned_rows(context: AppContext, user_id: int) -> dict[str, list[tuple[Any, ...]]]:
    """Every row that belongs to a user, directly or through its parent, as plain values."""
    tables: dict[str, Table] = dict(Base.metadata.tables)
    rows: dict[str, list[tuple[Any, ...]]] = {}
    volatile = {"last_seen_at", "last_used_at"}
    async with context.db.read_session() as session:
        for name, table in tables.items():
            owner = next((table.c[key] for key in ("user_id", "owner_user_id", "created_by") if key in table.c), None)
            if name == "users":
                condition = table.c.id == user_id
            elif owner is not None:
                condition = owner == user_id
            else:
                parents = [key for key in table.foreign_keys if "user_id" in key.column.table.c]
                if not parents:
                    continue
                parent = parents[0].column.table
                condition = parents[0].parent.in_(select(parent.c.id).where(parent.c.user_id == user_id))
            columns = [column for column in table.c if column.name not in volatile]
            found = await session.execute(select(*columns).where(condition))
            rows[name] = sorted((tuple(row) for row in found), key=repr)
    return rows


# --- isolation --------------------------------------------------------------------------------------


async def test_every_id_in_a_path_answers_404_for_another_user(
    app: FastAPI, context: AppContext, user_client: ApiClient, other_client: ApiClient
) -> None:
    estate = await build_estate(user_client, context)
    own = await build_estate(other_client, context)
    before = await owned_rows(context, user_client.user["id"])
    assert len([name for name, rows in before.items() if rows]) >= 20, "the owner has rows of every kind"

    checked = 0
    for (method, path), operation in operations(app):
        if path.startswith("/admin/"):
            continue
        names = [name for name in path_parameters(operation) if name not in SHARED_PATH_PARAMETERS]
        unknown = set(names) - set(estate.ids)
        assert not unknown, f"{method} {path}: add {unknown} to build_estate or SHARED_PATH_PARAMETERS"
        for foreign in names:
            # Everything else in the path is the caller's own, so only this one id can be refused.
            values = {**own.ids, "symbol": SYMBOL, "number": 1}
            context.limits.reset()
            refused = await other_client.request(
                method,
                API + path.format(**{**values, foreign: estate.ids[foreign]}),
                json=BODIES.get((method, path)),
            )
            assert refused.status_code == 404, (method, path, foreign, refused.status_code, refused.text)
            absent = await other_client.request(
                method, API + path.format(**{**values, foreign: ABSENT}), json=BODIES.get((method, path))
            )
            assert absent.json() == refused.json(), (method, path, "tells a foreign id from an absent one")
            checked += 1
    assert checked >= 70
    assert await owned_rows(context, user_client.user["id"]) == before


async def test_every_id_in_a_query_or_body_is_checked_for_ownership(
    app: FastAPI, context: AppContext, user_client: ApiClient, other_client: ApiClient
) -> None:
    estate = await build_estate(user_client, context)
    own = await build_estate(other_client, context)
    assert references(app) == set(REFERENCES) | NOT_REFERENCES, "a table of this module is out of date"
    before = await owned_rows(context, user_client.user["id"])

    for ((method, path), name), reference in REFERENCES.items():
        context.limits.reset()
        url = API + path.format(**own.ids, symbol=SYMBOL)
        # Fields the request needs besides the one under test are the caller's own.
        extra = {"POST /deployments": {"account_id", "strategy_id"}, "POST /agents": {"account_id"}}
        base = {key: own.ids[key] for key in extra.get(f"{method} {path}", set())}
        outcomes = []
        for value in (estate.ids[reference.kind], ABSENT):
            document = {**base, **reference.build(value)}
            if method == "GET":
                outcomes.append(await other_client.get(url, params=document))
            else:
                outcomes.append(await other_client.request(method, url, json=document))
        foreign, absent = outcomes
        where = (method, path, name, foreign.status_code, foreign.text[:300])
        assert foreign.status_code == absent.status_code, where
        if reference.outcome == "not_found":
            assert foreign.status_code == 404, where
            assert foreign.json() == absent.json(), where
        elif reference.outcome == "empty":
            field_name, nothing = reference.nothing
            assert foreign.status_code == 200 and foreign.json()[field_name] == nothing, where
        else:
            assert "Secret of alice" not in foreign.text, where
    assert await owned_rows(context, user_client.user["id"]) == before


async def test_lists_and_summaries_hold_only_the_callers_rows(
    app: FastAPI, context: AppContext, user_client: ApiClient, other_client: ApiClient
) -> None:
    """Every readable route without an id: what a user without any rows sees has nothing of the owner's."""
    skipped = {("GET", "/stream"), *PUBLIC}
    parameters = {
        "/market/search": {"q": "syn"},
        "/market/quotes": {"symbols": SYMBOL},
        "/market/bars": {"symbol": SYMBOL},
        "/proposals": {"status": "all"},
        "/accounts": {"include_closed": True},
        "/strategies": {"include_archived": True},
    }
    routes = [
        (route, operation)
        for route, operation in operations(app)
        if route[0] == "GET" and not route[1].startswith("/admin/") and route not in skipped
        and not (set(path_parameters(operation)) - {"symbol"})
    ]  # fmt: skip

    async def read_all() -> dict[str, Any]:
        documents: dict[str, Any] = {}
        for (_method, path), _operation in routes:
            context.limits.reset()
            response = await other_client.get(API + path.format(symbol=SYMBOL), params=parameters.get(path))
            assert response.status_code == 200, (path, response.text)
            documents[path] = response.json()
        return documents

    empty = await read_all()
    await build_estate(user_client, context)
    seen = await read_all()
    for path, document in seen.items():
        if path.startswith("/market/"):
            continue  # shared reference data; its timestamps move
        if path in {"/worlds", "/llm/usage", "/leaderboard"}:  # hold a current timestamp
            assert _shape(document) == _shape(empty[path]), path
            continue
        assert document == empty[path], path


def _shape(value: Any) -> Any:
    """The document without its timestamps."""
    if isinstance(value, dict):
        return {key: _shape(item) for key, item in value.items() if not key.endswith(("_ts", "_at", "end", "start"))}
    if isinstance(value, list):
        return [_shape(item) for item in value]
    return value


async def test_notifications_of_another_user_cannot_be_marked_read(
    context: AppContext, user_client: ApiClient, other_client: ApiClient
) -> None:
    mine = await context.identity.notify(user_client.user["id"], "test", "Private")
    answer = await other_client.post(f"{API}/notifications/read", json={"ids": [mine.id]})
    assert answer.json() == {"updated": 0, "unread": 0}
    assert (await user_client.get(f"{API}/notifications")).json()["items"][0]["read_at"] is None


# --- authentication, CSRF, scopes -------------------------------------------------------------------


def _absent_url(path: str, operation: dict[str, Any]) -> str:
    return API + path.format(
        **{name: SYMBOL if name in SHARED_PATH_PARAMETERS else ABSENT for name in path_parameters(operation)}
    )


async def test_every_route_needs_authentication_and_every_unsafe_one_the_csrf_token(
    app: FastAPI, context: AppContext, client: ApiClient, user_client: ApiClient, admin_client: ApiClient
) -> None:
    for signed_in in (user_client, admin_client):
        del signed_in.headers["X-CSRF-Token"]
    for route, operation in operations(app):
        method, path = route
        if route in PUBLIC:
            continue
        context.limits.reset()
        url = _absent_url(path, operation)
        anonymous = await client.request(method, url)
        assert anonymous.status_code == 401, (method, path, anonymous.text)
        assert anonymous.json()["error"]["code"] == "not_authenticated"
        if method == "GET":
            continue
        # The administrator passes every role check, so only the CSRF check can answer.
        for signed_in in (user_client, admin_client):
            unprotected = await signed_in.request(method, url)
            assert unprotected.status_code == 403, (method, path, unprotected.text)
            assert unprotected.json()["error"]["code"] == "csrf_failed", (method, path)


@pytest.mark.parametrize("role", ["user", "admin"])
async def test_a_temporary_password_opens_nothing_but_its_change(
    app: FastAPI, context: AppContext, admin_client: ApiClient, client: ApiClient, role: Literal["user", "admin"]
) -> None:
    user = await context.identity.create_user("carol", PASSWORD, role=role)
    reset = await admin_client.post(
        f"{API}/admin/users/{user.id}/reset-password", json={"current_password": admin_client.password}
    )
    signed_in = await client.login("carol", reset.json()["temporary_password"])
    assert signed_in.status_code == 200, signed_in.text

    refused = 0
    for route, operation in operations(app):
        method, path = route
        if route in PUBLIC:
            continue
        context.limits.reset()
        answer = await client.request(method, _absent_url(path, operation))
        if route in OPEN_BEFORE_PASSWORD_CHANGE:
            assert answer.status_code != 403, (method, path, answer.text)
            continue
        assert answer.status_code == 403, (method, path, answer.text)
        assert answer.json()["error"]["code"] == "password_change_required", (method, path)
        refused += 1
    assert refused >= 100


async def test_every_route_enforces_the_documented_token_scope(
    app: FastAPI, context: AppContext, admin_client: ApiClient, client_factory: ClientFactory
) -> None:
    """Even an administrator's token reaches nothing beyond its scopes."""

    async def bearer(*scopes: str) -> ApiClient:
        created = await admin_client.post(
            f"{API}/auth/tokens",
            json={"current_password": admin_client.password, "name": "script", "scopes": list(scopes)},
        )
        assert created.status_code == 201, created.text
        return await client_factory(headers={"Authorization": f"Bearer {created.json()['token']}"})

    everything = await bearer("read", "trade", "quant", "ai")
    single = {scope: await bearer(scope) for scope in ("read", "trade", "quant", "ai")}
    trading = {scope: await bearer(scope, "trade") for scope in ("quant", "ai")}
    for route, operation in operations(app):
        method, path = route
        if route in PUBLIC:
            continue
        context.limits.reset()
        url = _absent_url(path, operation)
        if session_only(method, path):
            refused = await everything.request(method, url)
            assert refused.status_code == 403, (method, path, refused.text)
            assert refused.json()["error"]["code"] == "token_not_allowed", (method, path)
            continue
        if method == "GET" or route in READ_ONLY_POSTS:
            continue
        segment = path.split("/")[1]
        allowed = WRITE_SCOPE_EXCEPTIONS.get(route) or {WRITE_SCOPE[segment]}
        if route in ALSO_NEEDS_TRADE:
            for scope, holder in {**single, **trading}.items():
                response = await holder.request(method, url)
                assert (response.status_code != 403) == (scope in allowed), (method, path, scope, response.text)
            allowed = set()
        for scope, holder in single.items():
            response = await holder.request(method, url)
            if scope in allowed:
                assert response.status_code != 403, (method, path, scope, response.text)
            else:
                assert response.status_code == 403, (method, path, scope, response.text)
                assert response.json()["error"]["code"] == "insufficient_scope", (method, path, scope)


async def test_tokens_die_with_their_user(
    context: AppContext, admin_client: ApiClient, user_client: ApiClient, client_factory: ClientFactory
) -> None:
    created = await user_client.post(
        f"{API}/auth/tokens", json={"current_password": user_client.password, "name": "script", "scopes": ["read"]}
    )
    script = await client_factory(headers={"Authorization": f"Bearer {created.json()['token']}"})
    assert (await script.get(f"{API}/auth/me")).status_code == 200
    target = f"{API}/admin/users/{user_client.user['id']}"
    assert (await admin_client.patch(target, json={"status": "disabled"})).status_code == 200
    assert (await script.get(f"{API}/auth/me")).status_code == 401
    assert (await admin_client.patch(target, json={"status": "active"})).status_code == 200
    assert (await script.get(f"{API}/auth/me")).status_code == 200
    async with context.db.write_session() as session:
        row = await session.get(ApiToken, created.json()["id"])
        assert row is not None and created.json()["token"] not in repr(row.as_dict())
        row.expires_at = utcnow() - timedelta(seconds=1)
    assert (await script.get(f"{API}/auth/me")).status_code == 401


@pytest.mark.parametrize("number", [2**63, -(2**63) - 1, 10**40])
async def test_ids_beyond_the_database_range_are_client_errors(
    app: FastAPI, context: AppContext, admin_client: ApiClient, number: int
) -> None:
    for (method, path), operation in operations(app):
        names = [name for name in path_parameters(operation) if name not in SHARED_PATH_PARAMETERS]
        if not names:
            continue
        context.limits.reset()
        url = API + path.format(**dict.fromkeys(names, number), symbol=SYMBOL, name="x", number=1)
        answer = await admin_client.request(method, url, json=BODIES.get((method, path)))
        assert answer.status_code in {404, 422}, (method, path, answer.status_code, answer.text)


def test_the_tables_name_existing_routes(app: FastAPI) -> None:
    known = {route for route, _operation in operations(app)}
    named = {
        *BODIES,
        *PUBLIC,
        *OPEN_BEFORE_PASSWORD_CHANGE,
        *READ_ONLY_POSTS,
        *WRITE_SCOPE_EXCEPTIONS,
        *ALSO_NEEDS_TRADE,
        *(route for route, _ in REFERENCES),
    }
    assert named <= known

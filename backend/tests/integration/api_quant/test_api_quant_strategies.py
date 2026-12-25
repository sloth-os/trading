"""The strategy library over HTTP: reference material, validation, versions, forks, the gallery."""

from __future__ import annotations

from typing import Any

import pytest

from tests.conftest import API, ApiClient
from tests.integration.api_quant.quant_support import CROSSOVER, create_strategy, spec


async def test_reference_lists_the_functions_and_the_spec_schema(user_client: ApiClient) -> None:
    response = await user_client.get(f"{API}/quant/reference")
    assert response.status_code == 200, response.text
    body = response.json()
    names = {function["name"] for function in body["language"]["functions"]}
    assert {"sma", "rsi", "crossover"} <= names
    assert {"universe", "signals", "params"} <= set(body["spec_schema"]["properties"])
    assert "start" in body["backtest_config_schema"]["properties"]
    assert body["limits"]["max_symbols"] == 50 and body["limits"]["max_backtest_years"] == 30

    templates = (await user_client.get(f"{API}/quant/templates")).json()
    assert len(templates) == 8 and {"key", "title", "category", "summary", "spec"} <= set(templates[0])


async def test_validate_reports_issues_with_json_paths(user_client: ApiClient) -> None:
    clean = await user_client.post(f"{API}/quant/validate", json={"spec": spec()})
    assert clean.status_code == 200 and clean.json()["valid"] is True

    broken = spec(signals={"long_entry": "smaa(close, fast) > 1", "long_exit": "close +"}, surprise=1)
    response = await user_client.post(f"{API}/quant/validate", json={"spec": broken})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["valid"] is False
    assert all(issue["level"] == "error" and issue["path"].startswith("$") for issue in body["issues"])
    assert any(issue["path"] == "$.surprise" for issue in body["issues"])

    wrong_logic = spec(signals={"long_entry": "smaa(close, fast) > 1"})
    paths = {
        issue["path"]
        for issue in (await user_client.post(f"{API}/quant/validate", json={"spec": wrong_logic})).json()["issues"]
    }
    assert "$.signals.long_entry" in paths


async def test_validate_returns_the_spec_as_it_is_stored(user_client: ApiClient) -> None:
    """The editor recognizes by it that a save has arrived whose answer was lost."""
    signals = {**spec()["signals"], "short_entry": None}
    typed = spec(signals=signals, risk={"stop_loss_pct": 0.05})
    checked = (await user_client.post(f"{API}/quant/validate", json={"spec": typed})).json()
    stored = await user_client.post(f"{API}/strategies", json={"spec": typed})
    assert stored.status_code == 201, stored.text
    assert checked["valid"] is True and checked["normalized"] == stored.json()["spec"] != typed
    broken = await user_client.post(f"{API}/quant/validate", json={"spec": {**typed, "surprise": 1}})
    assert (broken.json()["valid"], broken.json()["normalized"]) == (False, None)


async def test_saving_an_invalid_spec_answers_422_with_paths(user_client: ApiClient) -> None:
    broken = spec(indicators={"fast_ma": "sma(close, fast)", "slow_ma": "sma(volume_typo, slow)"})
    response = await user_client.post(f"{API}/strategies", json={"spec": broken})
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "invalid_strategy"
    assert any(issue["path"] == "$.indicators.slow_ma" for issue in error["details"]["issues"])
    assert error["details"]["fields"][0]["field"].startswith("$.")
    assert (await user_client.get(f"{API}/strategies")).json()["items"] == []

    both = await user_client.post(f"{API}/strategies", json={"spec": spec(), "template": "sma_crossover"})
    assert both.status_code == 422


async def test_strategy_crud_creates_a_version_for_every_spec_change(user_client: ApiClient) -> None:
    no_exit = spec(signals={"long_entry": "fast_ma > slow_ma"}, risk={})
    created = await create_strategy(user_client, no_exit, tags=["Trend", "trend", " Daily  bars "])
    strategy_id = created["id"]
    assert created["version"] == 1 and created["name"] == "Crossover" and created["visibility"] == "private"
    assert created["tags"] == ["trend", "daily bars"]
    assert any(issue["level"] == "warning" for issue in created["issues"])

    renamed = await user_client.patch(f"{API}/strategies/{strategy_id}", json={"name": "Renamed", "tags": ["x"]})
    assert renamed.status_code == 200 and renamed.json()["version"] == 1 and renamed.json()["name"] == "Renamed"

    changed = spec()
    changed["params"]["fast"]["value"] = 10
    updated = await user_client.patch(
        f"{API}/strategies/{strategy_id}", json={"spec": changed, "note": "slower fast average"}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["version"] == 2 and updated.json()["spec"]["params"]["fast"]["value"] == 10
    same = await user_client.patch(f"{API}/strategies/{strategy_id}", json={"spec": changed})
    assert same.json()["version"] == 2
    drafted = await user_client.patch(f"{API}/strategies/{strategy_id}", json={"spec": spec(), "source": "ai"})
    assert drafted.status_code == 200 and drafted.json()["version"] == 3
    # Only the optimizer's own route marks a version as its own.
    claimed = await user_client.patch(f"{API}/strategies/{strategy_id}", json={"spec": spec(), "source": "optimizer"})
    assert claimed.status_code == 422, claimed.text

    invalid = await user_client.patch(f"{API}/strategies/{strategy_id}", json={"spec": spec(universe=[])})
    assert invalid.status_code == 422 and invalid.json()["error"]["code"] == "invalid_strategy"

    versions = (await user_client.get(f"{API}/strategies/{strategy_id}/versions")).json()["items"]
    assert [(v["version"], v["source"], v["note"]) for v in versions] == [
        (3, "ai", ""),
        (2, "user", "slower fast average"),
        (1, "user", ""),
    ]
    assert versions[2]["spec"]["params"]["fast"]["value"] == 5

    archived = await user_client.patch(f"{API}/strategies/{strategy_id}", json={"archived": True})
    assert archived.json()["archived"] is True
    assert (await user_client.get(f"{API}/strategies")).json()["items"] == []
    listed = (await user_client.get(f"{API}/strategies", params={"include_archived": True})).json()["items"]
    assert [item["id"] for item in listed] == [strategy_id]

    assert (await user_client.delete(f"{API}/strategies/{strategy_id}")).status_code == 204
    assert (await user_client.get(f"{API}/strategies/{strategy_id}")).status_code == 404


async def test_templates_filters_and_pagination(user_client: ApiClient) -> None:
    from_template = await user_client.post(f"{API}/strategies", json={"template": "sma_crossover"})
    assert from_template.status_code == 201, from_template.text
    template = from_template.json()
    assert template["name"] == "SMA crossover" and template["tags"] == ["trend"]
    versions = (await user_client.get(f"{API}/strategies/{template['id']}/versions")).json()["items"]
    assert versions[0]["source"] == "template"
    assert (await user_client.post(f"{API}/strategies", json={"template": "nope"})).status_code == 404

    for number in range(3):
        await create_strategy(user_client, name=f"Mean reversion {number}", tags=["reversion"])
    tagged = (await user_client.get(f"{API}/strategies", params={"tag": "reversion", "limit": 2})).json()
    assert [item["name"] for item in tagged["items"]] == ["Mean reversion 2", "Mean reversion 1"]
    rest = (
        await user_client.get(
            f"{API}/strategies", params={"tag": "reversion", "limit": 2, "cursor": tagged["next_cursor"]}
        )
    ).json()
    assert [item["name"] for item in rest["items"]] == ["Mean reversion 0"] and rest["next_cursor"] is None
    accented = await create_strategy(user_client, name="Über 50 %_Tage")
    for query, expected in (("sma cross", template), ("über", accented), ("0 %_", accented)):
        found = (await user_client.get(f"{API}/strategies", params={"q": query})).json()["items"]
        assert [item["id"] for item in found] == [expected["id"]], query


@pytest.mark.settings(max_strategies_per_user=2)
async def test_the_library_has_a_quota(user_client: ApiClient) -> None:
    await create_strategy(user_client)
    await create_strategy(user_client)
    response = await user_client.post(f"{API}/strategies", json={"spec": spec()})
    assert response.status_code == 409 and response.json()["error"]["code"] == "strategy_limit_reached"


async def test_fork_and_gallery_isolation(user_client: ApiClient, other_client: ApiClient) -> None:
    private = await create_strategy(user_client, name="Private idea")
    shared = await create_strategy(user_client, name="Shared idea", visibility="public", tags=["trend"])

    gallery = (await other_client.get(f"{API}/strategies/public")).json()["items"]
    assert [entry["id"] for entry in gallery] == [shared["id"]]
    entry: dict[str, Any] = gallery[0]
    assert entry["author"] == "alice" and entry["spec"]["universe"] == CROSSOVER["universe"]
    assert set(entry) == {"id", "name", "description", "author", "tags", "version", "spec", "updated_at"}

    # Archiving takes a strategy out of the gallery, also for those who know its id.
    withdrawn = await create_strategy(user_client, name="Withdrawn idea", visibility="public")
    await user_client.patch(f"{API}/strategies/{withdrawn['id']}", json={"archived": True})
    assert len((await other_client.get(f"{API}/strategies/public")).json()["items"]) == 1
    assert (await other_client.post(f"{API}/strategies/{withdrawn['id']}/fork", json={})).status_code == 404
    assert (await user_client.post(f"{API}/strategies/{withdrawn['id']}/fork", json={})).status_code == 201

    # Another user's strategies are invisible outside the gallery, shared or not.
    for strategy in (private, shared):
        assert (await other_client.get(f"{API}/strategies/{strategy['id']}")).status_code == 404
        assert (await other_client.get(f"{API}/strategies/{strategy['id']}/versions")).status_code == 404
        patch = await other_client.patch(f"{API}/strategies/{strategy['id']}", json={"name": "Mine now"})
        assert patch.status_code == 404
        assert (await other_client.delete(f"{API}/strategies/{strategy['id']}")).status_code == 404
    assert (await other_client.get(f"{API}/strategies")).json()["items"] == []

    assert (await other_client.post(f"{API}/strategies/{private['id']}/fork")).status_code == 404
    forked = await other_client.post(f"{API}/strategies/{shared['id']}/fork", json={"name": "My copy"})
    assert forked.status_code == 201, forked.text
    copy = forked.json()
    assert copy["forked_from_id"] == shared["id"] and copy["visibility"] == "private" and copy["name"] == "My copy"
    versions = (await other_client.get(f"{API}/strategies/{copy['id']}/versions")).json()["items"]
    assert [v["source"] for v in versions] == ["fork"]

    # The fork is independent of its origin, and un-sharing removes the origin from the gallery.
    await user_client.patch(f"{API}/strategies/{shared['id']}", json={"visibility": "private"})
    assert (await other_client.get(f"{API}/strategies/public")).json()["items"] == []
    assert (await other_client.get(f"{API}/strategies/{copy['id']}")).status_code == 200
    own_fork = await user_client.post(f"{API}/strategies/{private['id']}/fork")
    assert own_fork.status_code == 201 and own_fork.json()["name"] == "Private idea (fork)"

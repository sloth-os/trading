"""Provider profiles: key binding, write-only keys, resolution order, bootstrap, endpoint checks."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from app.ai.providers import (
    DEMO_PROVIDER_NAME,
    KeyBindingError,
    ProviderCreate,
    ProviderUpdate,
    open_key,
    presets,
    seal_key,
)
from app.core.config import Settings
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.security import make_secret_box
from app.db.models import LLMProvider
from app.db.session import Database
from app.llm.demo import ScriptStep
from app.llm.types import LLMError, LLMErrorKind
from tests.unit.ai.ai_support import API_KEY, BASE_URL, AIStack, make_stack
from tests.unit.sim.fakes import make_user

#: Which provider answers: the web client names it by the same rule, tested with the same table.
ANSWERING_CASES: list[dict[str, Any]] = json.loads(
    (Path(__file__).parents[4] / "frontend/src/features/providers/answering.cases.json").read_text(encoding="utf-8")
)


@pytest.fixture
async def stack(db: Database, settings: Settings) -> AIStack:
    return make_stack(db, settings)


@pytest.fixture
async def alice(db: Database) -> int:
    return await make_user(db, "alice")


@pytest.fixture
async def bob(db: Database) -> int:
    return await make_user(db, "bob")


async def _row(db: Database, provider_id: int) -> LLMProvider:
    async with db.read_session() as session:
        row = await session.get(LLMProvider, provider_id)
    assert row is not None
    return row


def test_a_sealed_key_opens_only_with_its_own_binding(settings: Settings) -> None:
    box = make_secret_box(settings)
    sealed = seal_key(box, API_KEY, user_id=7, provider_id=3, base_url=BASE_URL)
    assert API_KEY not in sealed
    assert open_key(box, sealed, user_id=7, provider_id=3, base_url=BASE_URL + "/other/path") == API_KEY
    for binding in (
        {"user_id": 8, "provider_id": 3, "base_url": BASE_URL},
        {"user_id": 7, "provider_id": 4, "base_url": BASE_URL},
        {"user_id": 7, "provider_id": 3, "base_url": "https://evil.example.net/v1"},
        {"user_id": 7, "provider_id": 3, "base_url": "https://llm.example.com:8443/v1"},
        {"user_id": None, "provider_id": 3, "base_url": BASE_URL},
    ):
        with pytest.raises(KeyBindingError) as caught:
            open_key(box, sealed, **binding)  # type: ignore[arg-type]
        assert API_KEY not in str(caught.value)
    with pytest.raises(KeyBindingError):
        open_key(box, "not-a-ciphertext", user_id=7, provider_id=3, base_url=BASE_URL)


async def test_keys_are_write_only(stack: AIStack, alice: int) -> None:
    provider_id = await stack.add_provider(alice)
    view = await stack.providers.get(alice, provider_id)
    assert view.has_key and view.api_key_hint.endswith(API_KEY[-4:]) and len(view.api_key_hint) <= 6
    assert view.is_default, "the first provider of a user becomes the default"
    assert view.request_url == BASE_URL + "/chat/completions"
    row = await _row(stack.db, provider_id)
    assert API_KEY not in row.api_key_enc
    resolved = await stack.providers.resolve(alice)
    assert resolved.endpoint.api_key == API_KEY
    for text in (
        repr(view),
        repr(resolved),
        repr(resolved.endpoint),
        repr(ProviderCreate("n", "openai", api_key=API_KEY)),
    ):
        assert API_KEY not in text
    assert API_KEY not in repr(ProviderUpdate(api_key=API_KEY))


async def test_a_ciphertext_moved_to_another_row_is_useless(
    stack: AIStack, alice: int, bob: int, caplog: pytest.LogCaptureFixture
) -> None:
    source = await stack.add_provider(alice)
    target = await stack.add_provider(bob, api_key="")
    stolen = (await _row(stack.db, source)).api_key_enc
    async with stack.db.write_session() as session:
        row = await session.get(LLMProvider, target)
        assert row is not None
        row.api_key_enc = stolen
    with caplog.at_level(logging.DEBUG), pytest.raises(Conflict) as caught:
        await stack.providers.resolve(bob)
    assert caught.value.code == "llm_key_unusable"
    assert API_KEY not in caught.value.message and API_KEY not in caplog.text


async def test_changing_the_host_clears_the_key_and_a_path_change_keeps_it(stack: AIStack, alice: int) -> None:
    provider_id = await stack.add_provider(alice)
    await stack.providers.record_learned(await stack.providers.resolve(alice), {"streaming": False})
    assert (await _row(stack.db, provider_id)).capabilities
    same_host = await stack.providers.update(
        alice, provider_id, ProviderUpdate(base_url="https://llm.example.com/api/v2")
    )
    assert same_host.has_key
    assert (await stack.providers.resolve(alice)).endpoint.api_key == API_KEY
    assert (await _row(stack.db, provider_id)).capabilities == {}, "learned flags belong to the old URL"

    moved = await stack.providers.update(alice, provider_id, ProviderUpdate(base_url="https://other.example.org/v1"))
    assert not moved.has_key and moved.api_key_hint == ""
    assert (await stack.providers.resolve(alice)).endpoint.api_key == ""

    rekeyed = await stack.providers.update(
        alice, provider_id, ProviderUpdate(base_url="https://third.example.org/v1", api_key="sk-new-key-123456789")
    )
    assert rekeyed.has_key
    assert (await stack.providers.resolve(alice)).endpoint.api_key == "sk-new-key-123456789"
    cleared = await stack.providers.update(alice, provider_id, ProviderUpdate(api_key=""))
    assert not cleared.has_key


async def test_a_database_row_pointed_at_another_host_cannot_use_the_key(stack: AIStack, alice: int) -> None:
    provider_id = await stack.add_provider(alice)
    async with stack.db.write_session() as session:
        row = await session.get(LLMProvider, provider_id)
        assert row is not None
        row.base_url = "https://attacker.example.net/v1"
    with pytest.raises(Conflict) as caught:
        await stack.providers.resolve(alice)
    assert caught.value.code == "llm_key_unusable"


async def test_validation_of_urls_names_and_parameters(stack: AIStack, alice: int) -> None:
    with pytest.raises(ValidationFailed) as insecure:
        await stack.add_provider(alice, base_url="http://llm.example.com/v1")
    assert insecure.value.code == "invalid_base_url" and insecure.value.details["reason"] == "insecure_http"
    with pytest.raises(ValidationFailed):
        await stack.add_provider(alice, protocol="demo")
    with pytest.raises(ValidationFailed):
        await stack.add_provider(alice, params={"temperature": 9})
    with pytest.raises(ValidationFailed):
        await stack.add_provider(alice, capabilities={"no_such_flag": True})
    with pytest.raises(ValidationFailed):
        await stack.add_provider(alice, shared=True)
    normalized = await stack.add_provider(alice, base_url=" https://LLM.example.com/v1/chat/completions ")
    assert (await stack.providers.get(alice, normalized)).base_url == BASE_URL
    with pytest.raises(Conflict) as duplicate:
        await stack.add_provider(alice, name="mine")
    assert duplicate.value.code == "already_exists"


async def test_resolution_order(stack: AIStack, alice: int, bob: int) -> None:
    await stack.providers.bootstrap()
    demo = await stack.providers.resolve(alice)
    assert demo.demo and demo.protocol == "demo" and not demo.metered and demo.name == DEMO_PROVIDER_NAME

    shared = await stack.add_provider(None, name="Shared", shared=True)
    private_system = await stack.add_provider(None, name="Internal", shared=False)
    via_system = await stack.providers.resolve(alice)
    assert via_system.provider_id == shared and via_system.metered and via_system.system

    own = await stack.add_provider(alice, name="Own")
    second = await stack.add_provider(alice, name="Second", default_model="model-y")
    assert (await stack.providers.resolve(alice)).provider_id == own
    assert not (await stack.providers.resolve(alice)).metered
    explicit = await stack.providers.resolve(alice, second, model="model-z")
    assert (
        explicit.provider_id == second
        and explicit.model == "model-z"
        and explicit.endpoint.key.startswith(f"p{second}:model-z@")
    )
    assert (await stack.providers.resolve(alice, shared)).provider_id == shared

    # Another user's provider and an unshared system provider are never used: the call falls through.
    bobs = await stack.add_provider(bob, name="Bob's")
    assert (await stack.providers.resolve(alice, bobs)).provider_id == own
    assert (await stack.providers.resolve(alice, private_system)).provider_id == own
    for foreign in (bobs, private_system, 9999):
        with pytest.raises(NotFound):
            await stack.providers.resolve(alice, foreign, strict=True)
    with pytest.raises(NotFound):
        await stack.providers.get(alice, bobs)
    with pytest.raises(NotFound):
        await stack.providers.update(alice, bobs, ProviderUpdate(name="x"))

    await stack.providers.update(alice, second, ProviderUpdate(is_default=True))
    assert (await stack.providers.resolve(alice)).provider_id == second
    assert not (await stack.providers.get(alice, own)).is_default
    # An own provider that is not the default is asked only when it is named, so the shared one answers.
    await stack.providers.update(alice, second, ProviderUpdate(enabled=False))
    assert (await stack.providers.resolve(alice)).provider_id == shared
    assert (await stack.providers.resolve(alice, own)).provider_id == own


@pytest.mark.parametrize("case", ANSWERING_CASES, ids=[case["case"] for case in ANSWERING_CASES])
async def test_the_provider_that_answers(stack: AIStack, alice: int, case: dict[str, Any]) -> None:
    async with stack.db.write_session() as session:
        for provider in case["providers"]:
            demo = provider["kind"] == "demo"
            session.add(
                LLMProvider(
                    id=provider["id"],
                    user_id=alice if provider["kind"] == "own" else None,
                    name=f"Provider {provider['id']}",
                    protocol="demo" if demo else "openai",
                    base_url="" if demo else BASE_URL,
                    default_model="model-x",
                    shared=provider["kind"] != "own",
                    is_default=provider.get("default", False),
                    enabled=provider.get("enabled", True),
                )
            )
    chosen, answers = case["chosen"], case["answers"]
    if answers is None:
        with pytest.raises(Conflict) as nobody:
            await stack.providers.resolve(alice, chosen)
        assert nobody.value.code == "no_llm_provider"
    else:
        assert (await stack.providers.resolve(alice, chosen)).provider_id == answers
    if chosen not in (None, answers):
        with pytest.raises(NotFound):
            await stack.providers.resolve(alice, chosen, strict=True)


@pytest.mark.settings(demo_llm_enabled=False)
async def test_without_any_provider_the_call_is_refused(stack: AIStack, alice: int) -> None:
    await stack.providers.bootstrap()
    with pytest.raises(Conflict) as caught:
        await stack.providers.resolve(alice)
    assert caught.value.code == "no_llm_provider" and caught.value.status_code == 409
    own = await stack.add_provider(alice, default_model="")
    with pytest.raises(Conflict) as no_model:
        await stack.providers.resolve(alice)
    assert no_model.value.code == "no_llm_model"
    assert (await stack.providers.resolve(alice, own, model="picked")).model == "picked"


@pytest.mark.settings(
    system_llm_protocol="anthropic",
    system_llm_base_url="https://api.anthropic.com/v1/messages",
    system_llm_api_key="sk-ant-system-key-000111222",
    system_llm_model="claude-test",
    system_llm_name="House model",
)
async def test_bootstrap_creates_the_system_and_demo_providers_once(stack: AIStack, alice: int) -> None:
    await stack.providers.bootstrap()
    await stack.providers.bootstrap()
    system = await stack.providers.list_system()
    assert sorted(view.name for view in system) == sorted([DEMO_PROVIDER_NAME, "House model"])
    resolved = await stack.providers.resolve(alice)
    assert resolved.metered and resolved.endpoint.base_url == "https://api.anthropic.com"
    assert resolved.endpoint.api_key == "sk-ant-system-key-000111222" and resolved.model == "claude-test"
    # Ordinary users see that it exists, not where it points or what protects it.
    seen = {view.name: view for view in await stack.providers.list_for_user(alice)}
    assert (
        seen["House model"].base_url == ""
        and seen["House model"].api_key_hint == ""
        and not seen["House model"].editable
    )
    assert seen[DEMO_PROVIDER_NAME].demo
    with pytest.raises(Conflict):
        await stack.providers.delete(None, next(view.id for view in system if view.demo))


async def test_connection_test_is_recorded_metered_and_redacted(
    stack: AIStack, alice: int, caplog: pytest.LogCaptureFixture
) -> None:
    provider_id = await stack.add_provider(alice)
    stack.factory.script(ScriptStep(text="pong", learned={"streaming": False}))
    with caplog.at_level(logging.DEBUG):
        good = await stack.providers.test(alice, alice, provider_id)
        stack.factory.script(
            ScriptStep(error=LLMError(LLMErrorKind.AUTH, f"Incorrect API key provided: {API_KEY}", status=401))
        )
        bad = await stack.providers.test(alice, alice, provider_id)
    assert good.report.ok and not bad.report.ok and bad.report.error_kind == "auth" and bad.report.hint
    row = await _row(stack.db, provider_id)
    assert row.last_test_ok is False and row.last_error
    assert row.capabilities == {"models": {"model-x": {"learned": {"streaming": False}}}}
    for text in (bad.report.message, row.last_error, caplog.text):
        assert API_KEY not in text
    usage = await stack.usage_rows()
    assert [(item.feature, item.status, item.error_code) for item in usage] == [
        ("test", "ok", ""),
        ("test", "error", "auth"),
    ]


async def test_probe_uses_the_stored_key_only_for_the_same_host(stack: AIStack, alice: int, bob: int) -> None:
    provider_id = await stack.add_provider(alice)
    stack.factory.script("pong")
    same = await stack.providers.probe(
        alice, protocol="openai", base_url=BASE_URL + "/", model="m", owner_id=alice, provider_id=provider_id
    )
    assert same.report.ok and same.base_url == BASE_URL and stack.factory.endpoints[-1].api_key == API_KEY
    stack.factory.script("pong")
    await stack.providers.probe(
        alice,
        protocol="openai",
        base_url="https://elsewhere.example.org/v1",
        model="m",
        owner_id=alice,
        provider_id=provider_id,
    )
    assert stack.factory.endpoints[-1].api_key == ""
    with pytest.raises(NotFound):
        await stack.providers.probe(
            bob, protocol="openai", base_url=BASE_URL, model="m", owner_id=bob, provider_id=provider_id
        )
    async with stack.db.read_session() as session:
        assert len((await session.scalars(select(LLMProvider))).all()) == 1, "a probe stores nothing"


def test_presets_cover_both_protocols() -> None:
    listed = presets()
    assert {"openai", "anthropic"} == {item.protocol for item in listed}
    assert any(item.id == "ollama" and item.needs_allowlist for item in listed)
    assert all(item.base_url for item in listed)

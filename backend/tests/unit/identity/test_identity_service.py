"""The identity service against a real (temporary) database."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, update

from app.core.clock import utcnow
from app.core.config import Settings
from app.core.errors import Conflict, Forbidden, NotAuthenticated, NotFound, ValidationFailed
from app.core.events import EventBus
from app.core.security import hash_token
from app.db.models import ApiToken, AuditLog, AuthSession, Invite, Notification, User
from app.db.session import Database
from app.identity.runtime_settings import RuntimeSettings
from app.identity.schemas import AdminUserUpdate, ProfileUpdate, RegisterRequest
from app.identity.service import IdentityService

PASSWORD = "a-reasonable-password"


@pytest.fixture
def bus() -> EventBus:
    return EventBus()


@pytest.fixture
def runtime(settings: Settings, db: Database) -> RuntimeSettings:
    return RuntimeSettings(settings, db)


@pytest.fixture
def identity(db: Database, runtime: RuntimeSettings, bus: EventBus) -> IdentityService:
    return IdentityService(db, runtime.effective, bus)


def _signup(username: str, **fields: object) -> RegisterRequest:
    return RegisterRequest.model_validate({"username": username, "password": PASSWORD, **fields})


async def test_register_stores_only_hashes_and_signs_in(db: Database, identity: IdentityService) -> None:
    grant = await identity.register(_signup("  Alice ", email="Alice@Example.org"), ip="203.0.113.9")

    assert grant.user.username == "alice"
    assert grant.user.email == "alice@example.org"
    assert PASSWORD not in grant.user.password_hash and grant.user.password_hash.startswith("$argon2id$")
    assert grant.token not in repr(grant)
    async with db.read_session() as session:
        stored = await session.get(AuthSession, grant.session.id)
    assert stored is not None
    assert stored.token_hash == hash_token(grant.token) != grant.token
    assert stored.ip == "203.0.113.9"

    principal = await identity.authenticate_session(grant.token)
    assert principal.user.id == grant.user.id
    assert principal.method == "session" and principal.csrf_token == stored.csrf_token


async def test_first_registered_user_becomes_the_administrator(db: Database, identity: IdentityService) -> None:
    first = await identity.register(_signup("alice"))
    second = await identity.register(_signup("bob"))

    assert first.user.role == "admin"
    assert second.user.role == "user"
    async with db.read_session() as session:
        promoted = (await session.scalars(select(AuditLog).where(AuditLog.action == "admin.bootstrap"))).all()
    assert [(entry.user_id, entry.meta) for entry in promoted] == [(first.user.id, {"first_user": True})]


async def test_in_production_registering_never_makes_an_administrator(
    settings: Settings, db: Database, bus: EventBus
) -> None:
    identity = IdentityService(db, lambda: settings.model_copy(update={"env": "prod"}), bus)

    assert (await identity.register(_signup("first-visitor"))).user.role == "user"


async def test_registration_after_the_bootstrap_administrator_is_an_ordinary_user(
    settings: Settings, db: Database, bus: EventBus
) -> None:
    configured = settings.model_copy(update={"admin_username": "boss", "admin_password": SecretStr(PASSWORD)})
    identity = IdentityService(db, lambda: configured, bus)
    await identity.ensure_bootstrap_admin()

    assert (await identity.register(_signup("alice"))).user.role == "user"


async def test_register_rejects_duplicates_and_weak_passwords(identity: IdentityService) -> None:
    await identity.register(_signup("alice", email="a@example.org"))

    with pytest.raises(Conflict) as duplicate:
        await identity.register(_signup("ALICE"))
    assert duplicate.value.code == "already_exists"
    with pytest.raises(Conflict):
        await identity.register(_signup("carol", email="A@example.org"))
    with pytest.raises(ValidationFailed) as weak:
        await identity.register(RegisterRequest(username="dave", password="short"))
    assert weak.value.details["fields"][0]["field"] == "body.password"
    with pytest.raises(ValidationFailed):
        await identity.register(RegisterRequest(username="erin-the-great", password="Erin-The-Great"))


async def test_login_checks_credentials_and_locks_after_repeated_failures(
    db: Database, identity: IdentityService, settings: Settings
) -> None:
    user = (await identity.register(_signup("alice"))).user

    with pytest.raises(NotAuthenticated) as unknown:
        await identity.login("nobody", PASSWORD)
    with pytest.raises(NotAuthenticated) as wrong:
        await identity.login("alice", "wrong-password")
    assert unknown.value.code == wrong.value.code == "invalid_credentials"
    assert unknown.value.message == wrong.value.message

    assert (await identity.login("Alice", PASSWORD)).user.id == user.id  # success resets the counter
    for _ in range(settings.login_max_failures):
        with pytest.raises(NotAuthenticated):
            await identity.login("alice", "wrong-password")
    with pytest.raises(NotAuthenticated) as locked:
        await identity.login("alice", PASSWORD)
    assert (locked.value.code, locked.value.message) == (unknown.value.code, unknown.value.message)

    async with db.write_session() as session:
        await session.execute(
            update(User).where(User.id == user.id).values(locked_until=utcnow() - timedelta(seconds=1))
        )
    assert (await identity.login("alice", PASSWORD)).user.id == user.id


async def test_sessions_slide_up_to_the_absolute_limit_and_expire(db: Database, identity: IdentityService) -> None:
    grant = await identity.register(_signup("alice"))
    now = utcnow()

    async def rewrite(**values: object) -> None:
        async with db.write_session() as session:
            await session.execute(update(AuthSession).where(AuthSession.id == grant.session.id).values(**values))

    async def stored() -> AuthSession:
        async with db.read_session() as session:
            row = await session.get(AuthSession, grant.session.id)
        assert row is not None
        return row

    # Idle for a while: the next request pushes the sliding expiry forward.
    await rewrite(last_seen_at=now - timedelta(hours=1), expires_at=now + timedelta(minutes=5))
    await identity.authenticate_session(grant.token)
    assert (await stored()).expires_at > now + timedelta(days=6)

    # ... but never beyond the absolute expiry.
    absolute = now + timedelta(hours=2)
    await rewrite(last_seen_at=now - timedelta(hours=1), absolute_expires_at=absolute)
    await identity.authenticate_session(grant.token)
    assert (await stored()).expires_at == absolute

    await rewrite(expires_at=now - timedelta(seconds=1))
    with pytest.raises(NotAuthenticated) as expired:
        await identity.authenticate_session(grant.token)
    assert expired.value.code == "session_expired"
    with pytest.raises(NotAuthenticated):
        await identity.authenticate_session("not-a-session-token")


async def test_password_change_revokes_other_sessions(identity: IdentityService) -> None:
    first = await identity.register(_signup("alice"))
    second = await identity.login("alice", PASSWORD)

    with pytest.raises(NotAuthenticated):
        await identity.change_password(first.user.id, "wrong", "another-good-password", keep_session_id=None)
    revoked = await identity.change_password(
        first.user.id, PASSWORD, "another-good-password", keep_session_id=first.session.id
    )

    assert (revoked.revoked_sessions, revoked.revoked_tokens) == (1, 0)
    await identity.authenticate_session(first.token)
    with pytest.raises(NotAuthenticated):
        await identity.authenticate_session(second.token)
    with pytest.raises(NotAuthenticated):
        await identity.login("alice", PASSWORD)
    await identity.login("alice", "another-good-password")
    assert [row.id for row in await identity.list_sessions(first.user.id)][-1] == first.session.id


async def test_api_tokens_are_scoped_hashed_and_revocable(db: Database, identity: IdentityService) -> None:
    user = (await identity.register(_signup("alice"))).user
    other = (await identity.register(_signup("bob"))).user

    proof = await identity.confirm_password(user.id, PASSWORD)
    with pytest.raises(NotAuthenticated):  # somebody else's
        await identity.create_token(other.id, "script", ["trade"], 30, proof)
    token, secret = await identity.create_token(user.id, "script", ["trade"], 30, proof)

    assert secret.startswith("sqt_") and secret.startswith(token.prefix)
    assert token.scopes == ["read", "trade"]
    async with db.read_session() as session:
        row = await session.get(ApiToken, token.id)
    assert row is not None and row.token_hash == hash_token(secret) and secret not in row.token_hash
    principal = await identity.authenticate_token(secret)
    assert principal.method == "token" and principal.user.id == user.id
    assert principal.scopes == {"read", "trade"} and principal.csrf_token is None
    assert await identity.is_principal_valid(principal)

    with pytest.raises(NotFound):
        await identity.revoke_token(other.id, token.id)
    await identity.revoke_token(user.id, token.id)
    assert not await identity.is_principal_valid(principal)
    for candidate in (secret, "sqt_unknown", "Bearer-nonsense"):
        with pytest.raises(NotAuthenticated) as invalid:
            await identity.authenticate_token(candidate)
        assert invalid.value.code == "invalid_token"
    assert await identity.list_tokens(user.id) == []


async def test_invite_mode_consumes_single_use_codes(
    db: Database, identity: IdentityService, runtime: RuntimeSettings
) -> None:
    admin = await identity.create_user("root", PASSWORD, role="admin")
    await runtime.update({"registration_mode": "invite"}, updated_by=admin.id)
    invite, code = await identity.create_invite(admin.id, note="for carol")
    expired, expired_code = await identity.create_invite(admin.id)
    revoked, revoked_code = await identity.create_invite(admin.id)
    async with db.write_session() as session:
        await session.execute(
            update(Invite).where(Invite.id == expired.id).values(expires_at=utcnow() - timedelta(minutes=1))
        )
    await identity.revoke_invite(admin.id, revoked.id)

    with pytest.raises(Forbidden) as missing:
        await identity.register(_signup("carol"))
    assert missing.value.code == "invite_required"
    for bad in ("wrong-code", expired_code, revoked_code):
        with pytest.raises(Forbidden) as invalid:
            await identity.register(_signup("carol", invite_code=bad))
        assert invalid.value.code == "invalid_invite"

    assert (await identity.register(_signup("carol", invite_code=code))).user.username == "carol"
    with pytest.raises(Forbidden):
        await identity.register(_signup("dave", invite_code=code))
    async with db.read_session() as session:
        stored = await session.get(Invite, invite.id)
        assert stored is not None and stored.uses == 1 and stored.code_hash == hash_token(code)
        assert await session.scalar(select(func.count()).select_from(User)) == 2

    await runtime.update({"registration_mode": "closed"}, updated_by=admin.id)
    with pytest.raises(Forbidden) as closed:
        await identity.register(_signup("erin"))
    assert closed.value.code == "registration_closed"

    # Overrides survive a restart and can be removed again.
    reloaded = RuntimeSettings(runtime.base, db)
    await reloaded.load()
    assert reloaded.effective().registration_mode == "closed" and reloaded.overridden == ["registration_mode"]
    await runtime.update({"registration_mode": None}, updated_by=admin.id)
    assert runtime.effective().registration_mode == "open"


async def test_a_setting_that_is_set_back_to_the_configuration_follows_it_again(
    db: Database, runtime: RuntimeSettings, caplog: pytest.LogCaptureFixture
) -> None:
    async def restart(**configured: Any) -> RuntimeSettings:
        """The server starts again, with another configuration."""
        started = RuntimeSettings(runtime.base.model_copy(update=configured), db)
        with caplog.at_level("INFO", logger="app.identity.runtime_settings"):
            caplog.clear()
            await started.load()
        return started

    for changes in (
        {"registration_mode": "invite", "max_accounts_per_user": 20, "default_starting_cash": "5000"},
        {"registration_mode": "open", "default_starting_cash": "100000.00"},  # what the configuration says
    ):
        await runtime.update(changes, updated_by=None)
    assert runtime.overridden == ["max_accounts_per_user"]
    assert runtime.effective().registration_mode == "open"

    started = await restart(registration_mode="invite", max_accounts_per_user=3, default_starting_cash="7000")
    effective = started.effective()
    assert (effective.registration_mode, effective.default_starting_cash) == ("invite", "7000")
    # What was changed and left so wins over the configuration, and the operator reads it in the log.
    assert effective.max_accounts_per_user == 20 and started.overridden == ["max_accounts_per_user"]
    assert "max_accounts_per_user=20" in caplog.text and "registration_mode" not in caplog.text

    # A value the configuration has meanwhile, too, is no difference to it.
    same = await restart(max_accounts_per_user=20)
    assert same.overridden == [] and not caplog.records


async def test_bootstrap_admin_is_created_once_and_existing_users_are_promoted(
    db: Database, settings: Settings, bus: EventBus
) -> None:
    def service(**fields: object) -> IdentityService:
        configured = settings.model_copy(update=fields)
        return IdentityService(db, lambda: configured, bus)

    assert await service(admin_username="").ensure_bootstrap_admin() is None
    with pytest.raises(ValueError, match="no default password"):
        await service(admin_username="boss", admin_password=None).ensure_bootstrap_admin()
    with pytest.raises(ValueError, match="at least"):
        await service(admin_username="boss", admin_password=SecretStr("short")).ensure_bootstrap_admin()
    for guessable, reason in (
        ("1234567890", "most common passwords"),
        ("boss-2026-boss", "user name with little added"),
    ):
        with pytest.raises(ValueError, match=f"SQ_ADMIN_PASSWORD must not be .*{reason}"):
            await service(admin_username="boss", admin_password=SecretStr(guessable)).ensure_bootstrap_admin()

    configured = service(admin_username="Boss", admin_password=SecretStr("first-long-password"))
    created = await configured.ensure_bootstrap_admin()
    assert created is not None and created.role == "admin" and created.username == "boss"

    # A second start with a different password neither duplicates nor resets the account.
    again = await service(
        admin_username="boss", admin_password=SecretStr("other-long-password")
    ).ensure_bootstrap_admin()
    assert again is not None and again.id == created.id
    await configured.login("boss", "first-long-password")

    # Anybody may have registered the configured name first: promotion needs that account's own password.
    plain = await configured.create_user("carol", PASSWORD)
    for not_the_password in (None, SecretStr("somebody-elses-password")):
        with pytest.raises(ValueError, match="belongs to an ordinary user"):
            await service(admin_username="carol", admin_password=not_the_password).ensure_bootstrap_admin()
    async with db.read_session() as session:
        assert await session.scalar(select(User.role).where(User.id == plain.id)) == "user"
    promoted = await service(admin_username="carol", admin_password=SecretStr(PASSWORD)).ensure_bootstrap_admin()
    assert promoted is not None and promoted.id == plain.id and promoted.role == "admin"


async def test_profile_updates_merge_preferences(identity: IdentityService) -> None:
    user = (await identity.register(_signup("alice", email="a@example.org"))).user
    await identity.register(_signup("bob", email="b@example.org"))

    await identity.update_profile(user.id, ProfileUpdate(settings={"theme": "dark", "density": "compact"}))
    updated = await identity.update_profile(
        user.id, ProfileUpdate(display_name="Alice A.", locale="de-DE", settings={"density": None, "tz": "UTC"})
    )

    assert updated.display_name == "Alice A." and updated.locale == "de-DE"
    assert updated.settings == {"theme": "dark", "tz": "UTC"}
    assert updated.email == "a@example.org"  # untouched when omitted
    with pytest.raises(ValidationFailed) as unproven:
        await identity.update_profile(user.id, ProfileUpdate(email=""))
    assert unproven.value.details["fields"][0]["field"] == "body.current_password"
    proof = await identity.confirm_password(user.id, PASSWORD)
    with pytest.raises(Conflict):
        await identity.update_profile(user.id, ProfileUpdate(email="B@example.org"), proof)
    assert (await identity.update_profile(user.id, ProfileUpdate(email=""), proof)).email is None


async def test_account_deletion_needs_the_password_and_removes_owned_rows(
    db: Database, identity: IdentityService
) -> None:
    admin = await identity.create_user("root", PASSWORD, role="admin")
    grant = await identity.register(_signup("alice"))
    proof = await identity.confirm_password(grant.user.id, PASSWORD)
    await identity.create_token(grant.user.id, "script", ["read"], None, proof)
    await identity.notify(grant.user.id, "info", "Welcome")

    with pytest.raises(NotAuthenticated):
        await identity.delete_account(grant.user.id, "wrong-password")
    with pytest.raises(Conflict) as last_admin:
        await identity.delete_account(admin.id, PASSWORD)
    assert last_admin.value.code == "last_admin"

    await identity.delete_account(grant.user.id, PASSWORD)

    async with db.read_session() as session:
        assert await session.get(User, grant.user.id) is None
        for model in (AuthSession, ApiToken, Notification):
            assert await session.scalar(select(func.count()).select_from(model)) == 0, model.__name__
        actions = (await session.scalars(select(AuditLog.action))).all()
    assert "user.delete" in actions
    with pytest.raises(NotAuthenticated):
        await identity.authenticate_session(grant.token)


async def test_admin_can_disable_users_but_not_themselves(identity: IdentityService) -> None:
    admin = await identity.create_user("root", PASSWORD, role="admin")
    grant = await identity.register(_signup("alice"))

    with pytest.raises(Conflict) as own:
        await identity.admin_update_user(admin.id, admin.id, AdminUserUpdate(role="user"))
    assert own.value.code == "cannot_modify_self"

    disabled = await identity.admin_update_user(
        admin.id, grant.user.id, AdminUserUpdate(status="disabled", llm_daily_token_limit=5000)
    )
    assert disabled.status == "disabled" and disabled.llm_daily_token_limit == 5000
    with pytest.raises(NotAuthenticated):
        await identity.authenticate_session(grant.token)
    with pytest.raises(Forbidden) as refused:
        await identity.login("alice", PASSWORD)
    assert refused.value.code == "account_disabled"

    promotion = AdminUserUpdate(status="active", role="admin", llm_daily_token_limit=0)
    with pytest.raises(ValidationFailed) as unproven:
        await identity.admin_update_user(admin.id, grant.user.id, promotion)
    assert unproven.value.details["fields"][0]["field"] == "body.current_password"
    proof = await identity.confirm_password(admin.id, PASSWORD)
    restored = await identity.admin_update_user(admin.id, grant.user.id, promotion, proof)
    assert restored.role == "admin" and restored.llm_daily_token_limit == 0
    await identity.login("alice", PASSWORD)


async def test_the_allowance_of_a_user_is_a_number_none_at_all_or_the_servers(
    db: Database, identity: IdentityService
) -> None:
    admin = await identity.create_user("root", PASSWORD, role="admin")
    alice = await identity.create_user("alice", PASSWORD)

    async def give(**changes: Any) -> int | None:
        user = await identity.admin_update_user(admin.id, alice.id, AdminUserUpdate.model_validate(changes))
        return user.llm_daily_token_limit

    assert await give(llm_daily_token_limit=5000) == 5000
    assert await give(status="active") == 5000, "a change of something else leaves it alone"
    assert await give(llm_daily_token_limit=0) == 0
    assert await give(llm_daily_token_limit=None) is None
    async with db.read_session() as session:
        entries = (await session.scalars(select(AuditLog.meta).where(AuditLog.action == "admin.user_update"))).all()
    assert entries == [{"llm_daily_token_limit": value} for value in (5000, 0, None)]


async def test_notifications_are_listed_marked_and_announced(identity: IdentityService, bus: EventBus) -> None:
    alice = (await identity.register(_signup("alice"))).user
    bob = (await identity.register(_signup("bob"))).user
    alice_events, bob_events = bus.subscribe(alice.id), bus.subscribe(bob.id)

    first = await identity.notify(alice.id, "order", "Order filled", "AAPL x 10", ref_type="order", ref_id=5)
    second = await identity.notify(alice.id, "job", "Backtest finished")
    await identity.notify(bob.id, "info", "Hello Bob")

    event = alice_events.queue.get_nowait()
    assert (event.kind, event.user_id) == ("notification", alice.id)
    assert event.data == {
        "id": first.id,
        "kind": "order",
        "title": "Order filled",
        "ref_type": "order",
        "ref_id": "5",
    }
    assert alice_events.queue.qsize() == 1 and bob_events.queue.qsize() == 1

    page, next_id = await identity.list_notifications(alice.id, limit=1)
    assert [row.id for row in page] == [second.id] and next_id == second.id
    rest, end = await identity.list_notifications(alice.id, limit=1, before_id=next_id)
    assert [row.id for row in rest] == [first.id] and end is None
    assert rest[0].ref_id == "5"

    assert await identity.mark_notifications_read(bob.id, [first.id]) == 0  # not Bob's
    assert await identity.mark_notifications_read(alice.id, [first.id]) == 1
    assert await identity.unread_notifications(alice.id) == 1
    unread, _ = await identity.list_notifications(alice.id, limit=10, unread_only=True)
    assert [row.id for row in unread] == [second.id]
    assert await identity.mark_notifications_read(alice.id) == 1
    assert await identity.unread_notifications(alice.id) == 0
    assert await identity.unread_notifications(bob.id) == 1

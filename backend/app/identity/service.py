"""Identity: users, sessions, API tokens, invitations, notifications, audit trail.

Every method manages its own short transactions. Password hashing (deliberately slow) runs in a worker
thread and never inside a write transaction.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any, Final, Literal

from sqlalchemy import ColumnElement, bindparam, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.config import Settings
from app.core.errors import AppError, Conflict, Forbidden, NotAuthenticated, NotFound, ValidationFailed
from app.core.events import Event, EventBus
from app.core.security import (
    DUMMY_PASSWORD_HASH,
    constant_time_equals,
    hash_password,
    hash_token,
    new_temporary_password,
    new_token,
    verify_password,
)
from app.db.models import (
    ApiToken,
    AuditLog,
    AuthSession,
    Competition,
    CompetitionMember,
    Invite,
    InviteUse,
    KnownBrowser,
    Notification,
    User,
)
from app.db.session import Database
from app.identity import attempts
from app.identity.passwords import weakness
from app.identity.schemas import (
    TOKEN_SCOPES,
    AdminUserUpdate,
    ProfileUpdate,
    RegisterRequest,
    normalize_username,
)

__all__ = [
    "API_TOKEN_PREFIX",
    "IdentityService",
    "PasswordChanged",
    "PasswordProof",
    "PasswordReset",
    "Principal",
    "SessionGrant",
    "csrf_matches",
    "password_change_required",
]

log = logging.getLogger(__name__)

API_TOKEN_PREFIX: Final = "sqt_"  # noqa: S105 (a prefix, not a secret)
MAX_TOKENS_PER_USER: Final = 20
MAX_SESSIONS_PER_USER: Final = 30
#: How long a temporary password can be used to sign in and choose a new one.
TEMPORARY_PASSWORD_TTL: Final = timedelta(hours=72)
#: The id of no user.
_NOBODY: Final = 0
#: A session's ``last_seen_at`` and sliding expiry are refreshed at most this often.
_SESSION_TOUCH_INTERVAL: Final = timedelta(minutes=5)
_TOKEN_TOUCH_INTERVAL: Final = timedelta(minutes=1)
#: Expired and revoked sessions are kept this long before they are deleted.
_SESSION_RETENTION: Final = timedelta(days=2)
#: Part of every request, so it is made once: to build a statement takes longer than to run it.
_SESSION_OF_TOKEN: Final = (
    select(AuthSession, User)
    .join(User, User.id == AuthSession.user_id)
    .where(AuthSession.token_hash == bindparam("token_hash"))
)


@dataclass(frozen=True, slots=True)
class Principal:
    """An authenticated caller."""

    user: User
    method: Literal["session", "token"]
    session_id: int | None = None
    csrf_token: str | None = None
    token_id: int | None = None
    scopes: frozenset[str] = frozenset()

    @property
    def is_admin(self) -> bool:
        return self.user.role == "admin"


@dataclass(frozen=True, slots=True)
class SessionGrant:
    """A freshly created session. ``token`` and ``browser_token`` are cookie values; only their hashes are stored."""

    user: User
    session: AuthSession
    token: str
    browser_token: str
    #: Failed attempts on the account since its last sign-in.
    failed_sign_ins: int = 0

    def __repr__(self) -> str:
        return f"<SessionGrant user={self.user.id} session={self.session.id}>"


@dataclass(frozen=True, slots=True)
class PasswordProof:
    """The user has just repeated their password. It is worth nothing any more once the password changed."""

    user_id: int
    password_hash: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class PasswordChanged:
    revoked_sessions: int
    revoked_tokens: int


@dataclass(frozen=True, slots=True)
class PasswordReset:
    """The outcome of a password reset. Only the hash of ``temporary_password`` is stored."""

    user: User
    temporary_password: str = field(repr=False)
    expires_at: datetime
    revoked_sessions: int
    revoked_tokens: int
    closed_streams: int


def _invalid_credentials() -> NotAuthenticated:
    """The one answer to every failed sign-in, also to a right password while the account is locked."""
    return NotAuthenticated(
        "The user name or password is not correct. After several failed attempts signing in is paused for a while, "
        "even with the right password.",
        code="invalid_credentials",
    )


def _wrong_password() -> NotAuthenticated:
    return NotAuthenticated("The password is not correct.", code="invalid_credentials")


def _locked(seconds: float) -> Forbidden:
    """Only for a browser in which the user has signed in before: to anybody else it would tell that the name exists."""
    minutes = math.ceil(seconds / 60)
    return Forbidden(
        f"Too many wrong passwords in this browser. Try again in {minutes} {'minute' if minutes == 1 else 'minutes'}.",
        code="account_locked",
        headers={"Retry-After": str(math.ceil(seconds))},
    )


def password_change_required() -> Forbidden:
    return Forbidden("Choose a new password before you continue.", code="password_change_required")


def _field_error(field: str, message: str, kind: str = "value_error") -> ValidationFailed:
    return ValidationFailed(
        f"{field.rsplit('.', 1)[-1]}: {message}",
        details={"fields": [{"field": field, "message": message, "type": kind}]},
    )


class IdentityService:
    def __init__(self, db: Database, settings: Callable[[], Settings], bus: EventBus) -> None:
        """``settings`` returns the effective settings (administrators change some at run time)."""
        self._db = db
        self._settings = settings
        self._bus = bus

    # --- passwords ------------------------------------------------------------------------------

    async def _hash(self, password: str) -> str:
        return await asyncio.to_thread(hash_password, password, self._settings())

    async def _verify(self, password_hash: str, password: str) -> tuple[bool, bool]:
        return await asyncio.to_thread(verify_password, password_hash, password, self._settings())

    def _check_new_password(
        self, password: str, username: str, email: str | None, field: str = "body.password"
    ) -> None:
        settings = self._settings()
        minimum = settings.password_min_length
        if len(password) < minimum:
            raise _field_error(field, f"The password must be at least {minimum} characters long.", "string_too_short")
        problem = weakness(password, username=username, email=email, product=settings.app_name)
        if problem is not None:
            raise _field_error(field, f"The password {problem}.", "password_too_common")

    # --- registration and sign-in ---------------------------------------------------------------

    async def register(
        self,
        data: RegisterRequest,
        *,
        ip: str = "",
        user_agent: str = "",
        browser_token: str | None = None,
        session_token: str | None = None,
    ) -> SessionGrant:
        """Create a user according to the registration mode and sign them in (for the cookies see :meth:`login`).

        Outside production the first user of an installation becomes its administrator, so that a local
        trial needs no configuration. In production nobody gains the role by registering (whoever reaches a
        new server first would own it): administrators come from :meth:`ensure_bootstrap_admin`.
        """
        settings = self._settings()
        mode = settings.registration_mode
        if mode == "closed":
            raise Forbidden("Registration is closed on this server.", code="registration_closed")
        if mode == "invite" and not data.invite_code:
            raise Forbidden("An invitation code is required to register.", code="invite_required")
        self._check_new_password(data.password, data.username, data.email)
        password_hash = await self._hash(data.password)
        try:
            async with self._db.write_session() as session:
                # The invitation first: without a valid one nobody learns which names are taken.
                invite = await self._consume_invite(session, data.invite_code or "") if mode == "invite" else None
                await self._ensure_unique(session, data.username, data.email)
                is_first_user = settings.env != "prod" and await session.scalar(select(User.id).limit(1)) is None
                user = User(
                    username=data.username,
                    email=data.email,
                    display_name=data.display_name or data.username,
                    password_hash=password_hash,
                    role="admin" if is_first_user else "user",
                    last_login_at=utcnow(),
                )
                session.add(user)
                await session.flush()
                if invite is not None:
                    session.add(InviteUse(invite_id=invite.id, user_id=user.id))
                auth_session, tokens, ended = await self._begin_session(
                    session, user.id, ip, user_agent, browser_token=browser_token, session_token=session_token
                )
                self._audit(session, "user.register", user.id, ip=ip)
                if is_first_user:
                    self._audit(session, "admin.bootstrap", user.id, ip=ip, meta={"first_user": True})
                await session.flush()
        except IntegrityError as exc:
            raise Conflict("That user name or e-mail address is already taken.", code="already_exists") from exc
        self._end_streams(ended)
        return SessionGrant(user, auth_session, *tokens)

    async def login(
        self,
        username: str,
        password: str,
        *,
        ip: str = "",
        user_agent: str = "",
        browser_token: str | None = None,
        session_token: str | None = None,
    ) -> SessionGrant:
        """Verify credentials and start a session.

        ``browser_token`` and ``session_token`` are the cookies the browser presented. A browser that signed in to
        this account before has a counter and a lock of its own (:mod:`app.identity.attempts`); a session it still
        had ends, whoever it belonged to.

        An unknown name, a wrong password and an account that is locked for this browser get the same answer after
        the same work; only a known browser is told about its lock. Checking the password takes a while: a password
        change or a lock that happened meanwhile counts.
        """
        async with self._db.read_session() as session:
            user = await session.scalar(select(User).where(User.username == normalize_username(username)))
            # For nobody, too: a lookup less would tell that the name is unknown.
            browser = await attempts.find_browser(session, _NOBODY if user is None else user.id, browser_token)
        checked = user is not None and not attempts.locked_seconds(browser or user)
        matches, needs_rehash = await self._verify(
            user.password_hash if user is not None and checked else DUMMY_PASSWORD_HASH, password
        )
        if user is None or not checked or not matches:
            raise await self._refuse_login(user, browser, ip)
        if user.status != "active":
            raise Forbidden("This account is disabled.", code="account_disabled")
        new_hash = await self._hash(password) if needs_rehash else None
        async with self._db.write_session() as session:
            row = await session.get(User, user.id, with_for_update=True)
            if row is None or row.status != "active":
                raise _invalid_credentials()
            counter = await self._counter(session, row, browser)
            locked = attempts.locked_seconds(counter) > 0
            verified = row.password_hash == user.password_hash
            if verified and not locked:
                self._check_temporary_password(row)
                attempts.clear(counter)
                failed_sign_ins, row.failed_since_login = row.failed_since_login, 0
                row.last_login_at = utcnow()
                if new_hash is not None:
                    row.password_hash = new_hash
                trimmed = await self._trim_sessions(session, row.id)
                auth_session, tokens, ended = await self._begin_session(
                    session, row.id, ip, user_agent, browser_token=browser_token, session_token=session_token
                )
                self._audit(session, "user.login", row.id, ip=ip)
                await session.flush()
        if locked:  # meanwhile: the right password gets the answer a wrong one gets
            raise await self._refuse_login(user, browser, ip)
        if not verified:  # the stored hash is another one now: check against that
            return await self.login(
                username,
                password,
                ip=ip,
                user_agent=user_agent,
                browser_token=browser_token,
                session_token=session_token,
            )
        self._end_streams([*trimmed, *ended])
        return SessionGrant(row, auth_session, *tokens, failed_sign_ins=failed_sign_ins)

    async def _refuse_login(self, user: User | None, browser: KnownBrowser | None, ip: str) -> AppError:
        """Count and record a failed sign-in. Returns the answer."""
        refusal: AppError = _invalid_credentials()
        async with self._db.write_session() as session:
            user_id = _NOBODY if user is None else user.id
            row = await session.get(User, user_id, with_for_update=True)
            await session.execute(  # for nobody, too: the same statements take the same time
                update(User).where(User.id == user_id).values(failed_since_login=User.failed_since_login + 1)
            )
            if row is not None:
                counter = await self._counter(session, row, browser)
                locked = self._count_failure(session, row, counter, ip)
                if locked and isinstance(counter, KnownBrowser):
                    refusal = _locked(locked)
            await attempts.record_failure(
                session, attempts.LOGIN_FAILED, user_id=None if row is None else row.id, ip=ip
            )
        return refusal

    @staticmethod
    async def _counter(session: AsyncSession, user: User, browser: KnownBrowser | None) -> attempts.Counter:
        """The current state of what counts wrong passwords: the browser's row, or without one the user's."""
        row = None if browser is None else await session.get(KnownBrowser, browser.id, with_for_update=True)
        return user if row is None or row.user_id != user.id else row

    def _count_failure(self, session: AsyncSession, user: User, counter: attempts.Counter, ip: str) -> float:
        """Count a wrong password unless ``counter`` is locked. Returns the seconds of the lock that was found."""
        locked = attempts.locked_seconds(counter)
        if not locked:
            minutes = attempts.count_failure(counter, self._settings())
            if minutes is not None:
                known = isinstance(counter, KnownBrowser)
                self._audit(session, "user.locked", user.id, ip=ip, meta={"minutes": minutes, "known_browser": known})
        return locked

    async def confirm_password(
        self, user_id: int, password: str, *, session_id: int | None = None, ip: str = ""
    ) -> PasswordProof:
        """The password of a signed-in user again, before something that would outlast their session.

        Wrong answers count like failed sign-ins of the browser the session was started in, so an unlocked screen
        is no place to guess the password.
        """
        async with self._db.read_session() as session:
            user = await session.get(User, user_id)
            auth_session = None if session_id is None else await session.get(AuthSession, session_id)
            browser_id = None if auth_session is None else auth_session.browser_id
            browser = None if browser_id is None else await session.get(KnownBrowser, browser_id)
        if user is None:
            raise NotFound("User not found.")
        if locked := attempts.locked_seconds(browser or user):
            raise _locked(locked)
        matches, _ = await self._verify(user.password_hash, password)
        async with self._db.write_session() as session:
            row = await self._require_user(session, user_id)
            counter = await self._counter(session, row, browser)
            if matches:
                locked = attempts.locked_seconds(counter)
                if not locked and row.password_hash == user.password_hash:
                    attempts.clear(counter)
                    return PasswordProof(user_id, row.password_hash)
            else:
                locked = self._count_failure(session, row, counter, ip)
                await attempts.record_failure(session, attempts.PASSWORD_REFUSED, user_id=user_id, ip=ip)
        raise _locked(locked) if locked else _wrong_password()

    @staticmethod
    def _check_temporary_password(user: User) -> None:
        """For a caller who has just presented the right password: nobody else learns that it was a temporary one."""
        expires_at = user.temporary_password_expires_at
        if expires_at is not None and expires_at <= utcnow():
            raise Forbidden(
                "This temporary password has expired. Ask the administrator of this server for a new one.",
                code="temporary_password_expired",
            )

    async def logout(self, user_id: int, session_id: int) -> None:
        """End the session, also for the other tabs of the browser: their event streams end with it."""
        await self.revoke_session(user_id, session_id)

    async def _begin_session(
        self,
        session: AsyncSession,
        user_id: int,
        ip: str,
        user_agent: str,
        *,
        browser_token: str | None,
        session_token: str | None,
    ) -> tuple[AuthSession, tuple[str, str], list[int]]:
        """Start a session in place of the one the browser had. Returns its row, the values of the two cookies and
        the ids of the sessions that ended."""
        settings = self._settings()
        now = utcnow()
        ended: list[int] = []
        if session_token:
            former = await session.scalar(
                select(AuthSession).where(
                    AuthSession.token_hash == hash_token(session_token), AuthSession.revoked_at.is_(None)
                )
            )
            if former is not None:
                former.revoked_at = now
                ended.append(former.id)
        browser, fresh_browser_token = await attempts.remember_browser(session, user_id, browser_token)
        absolute = now + timedelta(hours=settings.session_absolute_ttl_hours)
        token = new_token()
        auth_session = AuthSession(
            user_id=user_id,
            token_hash=hash_token(token),
            csrf_token=new_token(),
            expires_at=min(now + timedelta(hours=settings.session_ttl_hours), absolute),
            absolute_expires_at=absolute,
            last_seen_at=now,
            ip=ip[:64],
            user_agent=user_agent[:255],
            browser_id=browser.id,
        )
        session.add(auth_session)
        return auth_session, (token, fresh_browser_token), ended

    def _end_streams(self, session_ids: Iterable[int]) -> None:
        """After the commit: an idle tab learns at once, and not from its next request, that its session is over."""
        for session_id in session_ids:
            self._bus.end_session(session_id)

    async def _trim_sessions(self, session: AsyncSession, user_id: int) -> list[int]:
        """Keep the number of live sessions per user bounded: the oldest ones are revoked. Returns their ids."""
        now = utcnow()
        live = (
            await session.scalars(
                select(AuthSession)
                .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None), AuthSession.expires_at > now)
                .order_by(AuthSession.last_seen_at.desc())
                .offset(MAX_SESSIONS_PER_USER - 1)
            )
        ).all()
        for stale in live:
            stale.revoked_at = now
        return [stale.id for stale in live]

    async def _ensure_unique(self, session: AsyncSession, username: str, email: str | None) -> None:
        clauses = [User.username == username]
        if email:
            clauses.append(User.email == email)
        if await session.scalar(select(User.id).where(or_(*clauses)).limit(1)) is not None:
            raise Conflict("That user name or e-mail address is already taken.", code="already_exists")

    async def _consume_invite(self, session: AsyncSession, code: str) -> Invite:
        """Count one more account for the invitation. The write transaction (its row lock on PostgreSQL) makes
        registrations with the same code wait for each other, so it never counts beyond its number."""
        invite = await session.scalar(
            select(Invite).where(Invite.code_hash == hash_token(code.strip())).with_for_update()
        )
        now = utcnow()
        if (
            invite is None
            or invite.revoked_at is not None
            or invite.uses >= invite.max_uses
            or (invite.expires_at is not None and invite.expires_at <= now)
        ):
            raise Forbidden("The invitation code is not valid or was already used.", code="invalid_invite")
        invite.uses += 1
        return invite

    # --- authentication of requests -------------------------------------------------------------

    async def authenticate_session(self, token: str) -> Principal:
        """Resolve a session cookie. Raises ``session_expired`` for unknown, expired or revoked sessions."""
        now = utcnow()
        async with self._db.read_session() as session:
            row = (await session.execute(_SESSION_OF_TOKEN, {"token_hash": hash_token(token)})).first()
        if row is None:
            raise NotAuthenticated("The session has expired. Sign in again.", code="session_expired")
        auth_session, user = row
        if (
            auth_session.revoked_at is not None
            or auth_session.expires_at <= now
            or auth_session.absolute_expires_at <= now
            or user.status != "active"
        ):
            raise NotAuthenticated("The session has expired. Sign in again.", code="session_expired")
        if now - auth_session.last_seen_at >= _SESSION_TOUCH_INTERVAL:
            sliding = min(now + timedelta(hours=self._settings().session_ttl_hours), auth_session.absolute_expires_at)
            async with self._db.write_session() as session:
                await session.execute(
                    update(AuthSession)
                    .where(AuthSession.id == auth_session.id, AuthSession.revoked_at.is_(None))
                    .values(last_seen_at=now, expires_at=sliding)
                )
        return Principal(
            user=user,
            method="session",
            session_id=auth_session.id,
            csrf_token=auth_session.csrf_token,
            scopes=frozenset(TOKEN_SCOPES),
        )

    async def authenticate_token(self, token: str) -> Principal:
        """Resolve a personal API token (``sqt_...``)."""
        invalid = NotAuthenticated("The API token is not valid.", code="invalid_token")
        if not token.startswith(API_TOKEN_PREFIX) or len(token) > 200:
            raise invalid
        now = utcnow()
        async with self._db.read_session() as session:
            row = (
                await session.execute(
                    select(ApiToken, User)
                    .join(User, User.id == ApiToken.user_id)
                    .where(ApiToken.token_hash == hash_token(token))
                )
            ).first()
        if row is None:
            raise invalid
        api_token, user = row
        if (
            api_token.revoked_at is not None
            or (api_token.expires_at is not None and api_token.expires_at <= now)
            or user.status != "active"
        ):
            raise invalid
        if api_token.last_used_at is None or now - api_token.last_used_at >= _TOKEN_TOUCH_INTERVAL:
            async with self._db.write_session() as session:
                await session.execute(update(ApiToken).where(ApiToken.id == api_token.id).values(last_used_at=now))
        return Principal(
            user=user,
            method="token",
            token_id=api_token.id,
            scopes=frozenset(api_token.scopes) | {"read"},
        )

    async def is_principal_valid(self, principal: Principal) -> bool:
        """Whether a previously authenticated caller may still act (used by long-lived streams)."""
        now = utcnow()
        async with self._db.read_session() as session:
            user = await session.get(User, principal.user.id)
            if user is None or user.status != "active":
                return False
            if principal.session_id is not None:
                auth_session = await session.get(AuthSession, principal.session_id)
                return (
                    auth_session is not None
                    and auth_session.revoked_at is None
                    and auth_session.expires_at > now
                    and auth_session.absolute_expires_at > now
                )
            if principal.token_id is not None:
                api_token = await session.get(ApiToken, principal.token_id)
                return (
                    api_token is not None
                    and api_token.revoked_at is None
                    and (api_token.expires_at is None or api_token.expires_at > now)
                )
        return False

    # --- profile --------------------------------------------------------------------------------

    async def get_user(self, user_id: int) -> User:
        async with self._db.read_session() as session:
            user = await session.get(User, user_id)
        if user is None:
            raise NotFound("User not found.")
        return user

    async def find_user(self, username: str) -> User:
        async with self._db.read_session() as session:
            user = await session.scalar(select(User).where(User.username == normalize_username(username)))
        if user is None:
            raise NotFound("User not found.")
        return user

    async def update_profile(self, user_id: int, changes: ProfileUpdate, proof: PasswordProof | None = None) -> User:
        """Apply the fields present in ``changes``. Preference keys are merged; ``null`` removes a key. Another
        e-mail address needs a ``proof``: it may one day be the way to a new password."""
        provided = changes.model_fields_set
        try:
            async with self._db.write_session() as session:
                user = await self._require_user(session, user_id)
                if "display_name" in provided and changes.display_name is not None:
                    user.display_name = changes.display_name or user.username
                if "locale" in provided and changes.locale is not None:
                    user.locale = changes.locale
                if "email" in provided and changes.email != user.email:
                    self._check_proof(user, proof, "the e-mail address")
                    if changes.email is not None:
                        taken = await session.scalar(
                            select(User.id).where(User.email == changes.email, User.id != user_id)
                        )
                        if taken is not None:
                            raise Conflict("That e-mail address is already in use.", code="already_exists")
                    user.email = changes.email
                if "settings" in provided and changes.settings is not None:
                    merged = dict(user.settings)
                    for key, value in changes.settings.items():
                        if value is None:
                            merged.pop(key, None)
                        else:
                            merged[key] = value
                    user.settings = merged
        except IntegrityError as exc:
            raise Conflict("That e-mail address is already in use.", code="already_exists") from exc
        return user

    async def change_password(
        self,
        user_id: int,
        current: str,
        new: str,
        *,
        keep_session_id: int | None,
        revoke_tokens: bool = True,
        ip: str = "",
    ) -> PasswordChanged:
        """Change the password, revoke every other session and, unless told otherwise, all API tokens.

        This also ends the state after a password reset, in which the user can do nothing else.
        """
        proof = await self.confirm_password(user_id, current, session_id=keep_session_id, ip=ip)
        user = await self.get_user(user_id)
        self._check_temporary_password(user)
        self._check_new_password(new, user.username, user.email, "body.new_password")
        if user.must_change_password and new == current:
            raise _field_error("body.new_password", "The new password must not be the temporary one.")
        new_hash = await self._hash(new)
        async with self._db.write_session() as session:
            row = await self._require_user(session, user_id)
            self._check_proof(row, proof)
            row.password_hash = new_hash
            row.must_change_password = False
            row.temporary_password_expires_at = None
            attempts.clear(row)
            ended = await self._revoke_sessions(session, user_id, except_session_id=keep_session_id)
            changed = PasswordChanged(
                revoked_sessions=len(ended),
                revoked_tokens=await self._revoke_tokens(session, user_id) if revoke_tokens else 0,
            )
            self._audit(session, "user.password_change", user_id, ip=ip, meta=asdict(changed))
        self._end_streams(ended)
        return changed

    @staticmethod
    def _check_proof(user: User, proof: PasswordProof | None, purpose: str = "") -> None:
        """``user`` is the locked row. Without a proof the client learns which field is missing."""
        if proof is None:
            raise _field_error("body.current_password", f"Your password is needed to change {purpose}.", "missing")
        if (proof.user_id, proof.password_hash) != (user.id, user.password_hash):  # changed meanwhile
            raise _wrong_password()

    async def delete_account(self, user_id: int, password: str, *, session_id: int | None = None, ip: str = "") -> None:
        """Delete the user and, through cascades, everything they own. Needs the current password."""
        proof = await self.confirm_password(user_id, password, session_id=session_id, ip=ip)
        async with self._db.write_session() as session:
            # The administrators too: two of them who leave at the same time must not both count the other.
            others = await self._lock_users(session, or_(User.id == user_id, User.role == "admin"))
            row = others.pop(user_id, None)
            if row is None:
                raise NotFound("User not found.")
            self._check_proof(row, proof)
            if row.role == "admin":
                if not any(other.role == "admin" and other.status == "active" for other in others.values()):
                    raise Conflict("The only administrator cannot delete their account.", code="last_admin")
            await self._leave_results(session, user_id)
            await session.delete(row)
            # The name stays with the other audit entries: without it nobody could tell whose number that was.
            meta = {"username": row.username}
            self._audit(session, "user.delete", None, target_type="user", target_id=str(user_id), ip=ip, meta=meta)

    @staticmethod
    async def _leave_results(session: AsyncSession, user_id: int) -> None:
        """Final standings of competitions belong to the other members, too: the result stays, the name goes."""
        competitions = await session.scalars(
            select(Competition)
            .join(CompetitionMember, CompetitionMember.competition_id == Competition.id)
            .where(CompetitionMember.user_id == user_id)
        )
        for competition in competitions:
            if competition.final_standings is not None:
                competition.final_standings = [
                    {**entry, "name": "Deleted user"} if entry["user_id"] == user_id else entry
                    for entry in competition.final_standings
                ]

    async def _require_user(self, session: AsyncSession, user_id: int) -> User:
        """The user's row, locked for the rest of the transaction (SQLite has one writer at a time anyway)."""
        user = await session.get(User, user_id, with_for_update=True)
        if user is None:
            raise NotFound("User not found.")
        return user

    @staticmethod
    async def _lock_users(session: AsyncSession, condition: ColumnElement[bool]) -> dict[int, User]:
        """Several users by id, locked in ascending order so that two transactions never wait for each other."""
        rows = await session.scalars(select(User).where(condition).order_by(User.id).with_for_update())
        return {row.id: row for row in rows}

    # --- sessions -------------------------------------------------------------------------------

    async def list_sessions(self, user_id: int) -> Sequence[AuthSession]:
        """The user's live sessions, most recently used first."""
        now = utcnow()
        async with self._db.read_session() as session:
            return (
                await session.scalars(
                    select(AuthSession)
                    .where(
                        AuthSession.user_id == user_id,
                        AuthSession.revoked_at.is_(None),
                        AuthSession.expires_at > now,
                        AuthSession.absolute_expires_at > now,
                    )
                    .order_by(AuthSession.last_seen_at.desc(), AuthSession.id.desc())
                )
            ).all()

    async def revoke_session(self, user_id: int, session_id: int) -> None:
        async with self._db.write_session() as session:
            row = await session.get(AuthSession, session_id)
            if row is None or row.user_id != user_id:
                raise NotFound("Session not found.")
            if row.revoked_at is None:
                row.revoked_at = utcnow()
        self._end_streams([session_id])

    async def revoke_all_sessions(self, user_id: int, *, except_session_id: int | None = None) -> int:
        async with self._db.write_session() as session:
            ended = await self._revoke_sessions(session, user_id, except_session_id=except_session_id)
        self._end_streams(ended)
        return len(ended)

    async def _revoke_sessions(
        self, session: AsyncSession, user_id: int, *, except_session_id: int | None
    ) -> list[int]:
        """Returns the ids of the sessions; their streams are for the caller to end, after the commit."""
        statement = (
            update(AuthSession)
            .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=utcnow())
        )
        if except_session_id is not None:
            statement = statement.where(AuthSession.id != except_session_id)
        return list(await session.scalars(statement.returning(AuthSession.id)))

    async def purge_expired_sessions(self) -> int:
        """Delete sessions that expired or were revoked a while ago, and browsers nobody has signed in with for a
        year (periodic housekeeping). Returns the number of sessions."""
        cutoff = utcnow() - _SESSION_RETENTION
        async with self._db.write_session() as session:
            await session.execute(
                delete(KnownBrowser).where(KnownBrowser.last_used_at < utcnow() - attempts.KNOWN_BROWSER_TTL)
            )
            result = await session.execute(
                delete(AuthSession).where(
                    or_(
                        AuthSession.expires_at < cutoff,
                        AuthSession.absolute_expires_at < cutoff,
                        AuthSession.revoked_at < cutoff,
                    )
                )
            )
        return int(getattr(result, "rowcount", 0) or 0)

    # --- API tokens -----------------------------------------------------------------------------

    async def list_tokens(self, user_id: int) -> Sequence[ApiToken]:
        async with self._db.read_session() as session:
            return (
                await session.scalars(
                    select(ApiToken)
                    .where(ApiToken.user_id == user_id, ApiToken.revoked_at.is_(None))
                    .order_by(ApiToken.id.desc())
                )
            ).all()

    async def create_token(
        self,
        user_id: int,
        name: str,
        scopes: Sequence[str],
        expires_in_days: int | None,
        proof: PasswordProof,
    ) -> tuple[ApiToken, str]:
        """Create a personal API token, without an end when ``expires_in_days`` is ``None``. Returns the row and the
        secret, which is never stored."""
        unknown = set(scopes) - set(TOKEN_SCOPES)
        if unknown:
            raise _field_error("body.scopes", f"unknown scope: {', '.join(sorted(unknown))}")
        granted = [scope for scope in TOKEN_SCOPES if scope in scopes or scope == "read"]
        secret = new_token(API_TOKEN_PREFIX)
        now = utcnow()
        async with self._db.write_session() as session:
            user = await self._require_user(session, user_id)  # locked: parallel requests count each other's tokens
            if user.must_change_password:  # reset meanwhile: the tokens it revoked must stay the last ones
                raise password_change_required()
            self._check_proof(user, proof)
            count = await session.scalar(
                select(func.count())
                .select_from(ApiToken)
                .where(ApiToken.user_id == user_id, ApiToken.revoked_at.is_(None))
            )
            if (count or 0) >= MAX_TOKENS_PER_USER:
                raise Conflict(f"At most {MAX_TOKENS_PER_USER} API tokens are allowed.", code="token_limit_reached")
            token = ApiToken(
                user_id=user_id,
                name=name,
                prefix=secret[:10],
                token_hash=hash_token(secret),
                scopes=granted,
                expires_at=None if expires_in_days is None else now + timedelta(days=expires_in_days),
            )
            session.add(token)
            self._audit(session, "token.create", user_id, meta={"scopes": granted})
            await session.flush()
        return token, secret

    async def revoke_token(self, user_id: int, token_id: int) -> None:
        async with self._db.write_session() as session:
            row = await session.get(ApiToken, token_id)
            if row is None or row.user_id != user_id or row.revoked_at is not None:
                raise NotFound("API token not found.")
            row.revoked_at = utcnow()
            self._audit(session, "token.revoke", user_id, target_type="api_token", target_id=str(token_id))

    async def _revoke_tokens(self, session: AsyncSession, user_id: int) -> int:
        result = await session.execute(
            update(ApiToken)
            .where(ApiToken.user_id == user_id, ApiToken.revoked_at.is_(None))
            .values(revoked_at=utcnow())
        )
        return int(getattr(result, "rowcount", 0) or 0)

    # --- administration -------------------------------------------------------------------------

    async def ensure_bootstrap_admin(self) -> User | None:
        """Create the administrator named in the settings, or promote the existing user of that name.

        Somebody else may have registered the name first, so an ordinary user is promoted only when the
        configured password is that account's password. An existing user's password is never changed.
        Returns ``None`` when no administrator is configured.
        """
        settings = self._settings()
        username = normalize_username(settings.admin_username)
        if not username:
            return None
        password = settings.admin_password.get_secret_value() if settings.admin_password is not None else ""
        async with self._db.read_session() as session:
            existing = await session.scalar(select(User).where(User.username == username))
        if existing is not None:
            if existing.role != "admin":
                if not (await self._verify(existing.password_hash, password))[0]:
                    raise ValueError(
                        f"SQ_ADMIN_USERNAME={username} belongs to an ordinary user and SQ_ADMIN_PASSWORD is not that "
                        "account's password: set the matching password to promote it, or choose another user name"
                    )
                async with self._db.write_session() as session:
                    row = await self._require_user(session, existing.id)
                    row.role = "admin"
                    self._audit(session, "admin.bootstrap", row.id, meta={"promoted": True})
                    return row
            return existing
        if not password:
            raise ValueError("SQ_ADMIN_USERNAME is set but SQ_ADMIN_PASSWORD is empty: there is no default password")
        if len(password) < settings.password_min_length:
            raise ValueError(f"SQ_ADMIN_PASSWORD must be at least {settings.password_min_length} characters long")
        if (problem := weakness(password, username=username, product=settings.app_name)) is not None:
            raise ValueError(f"SQ_ADMIN_PASSWORD {problem}")
        user = await self.create_user(username, password, role="admin", audit_action="admin.bootstrap")
        log.info("created the bootstrap administrator account")
        return user

    async def create_user(
        self,
        username: str,
        password: str,
        *,
        role: Literal["admin", "user"] = "user",
        display_name: str = "",
        email: str | None = None,
        audit_action: str = "user.create",
    ) -> User:
        """Create a user directly, regardless of the registration mode (bootstrap, tools, tests)."""
        username = normalize_username(username)
        password_hash = await self._hash(password)
        try:
            async with self._db.write_session() as session:
                await self._ensure_unique(session, username, email)
                user = User(
                    username=username,
                    display_name=display_name or username,
                    email=email,
                    password_hash=password_hash,
                    role=role,
                )
                session.add(user)
                await session.flush()
                self._audit(session, audit_action, user.id)
        except IntegrityError as exc:
            raise Conflict("That user name or e-mail address is already taken.", code="already_exists") from exc
        return user

    async def list_users(
        self, *, limit: int, before_id: int | None = None, query: str = ""
    ) -> tuple[Sequence[User], int | None]:
        """Users, newest first. Returns the page and the id to continue from (``None`` at the end)."""
        statement = select(User)
        if query:
            statement = statement.where(
                User.username.icontains(query, autoescape=True) | User.display_name.icontains(query, autoescape=True)
            )
        async with self._db.read_session() as session:
            return await _page(session, statement, User.id, limit, before_id)

    async def admin_update_user(
        self,
        admin_id: int,
        user_id: int,
        changes: AdminUserUpdate,
        proof: PasswordProof | None = None,
        *,
        ip: str = "",
    ) -> User:
        """Change a user's role, status or model quota. Administrators cannot change themselves, and giving the
        administrator role needs a ``proof`` of the acting one.

        The acting administrator's rights are checked again inside the transaction: two administrators who
        remove each other at the same time would otherwise leave none.
        """
        provided = changes.model_fields_set
        async with self._db.write_session() as session:
            users = await self._lock_users(session, User.id.in_({admin_id, user_id}))
            acting, user = users.get(admin_id), users.get(user_id)
            if acting is None or acting.role != "admin" or acting.status != "active":
                raise Forbidden("Administrator rights are required.")
            if user is None:
                raise NotFound("User not found.")
            if user_id == admin_id and (
                (changes.role is not None and changes.role != user.role)
                or (changes.status is not None and changes.status != user.status)
            ):
                raise Conflict("Administrators cannot change their own role or status.", code="cannot_modify_self")
            meta: dict[str, Any] = {}
            ended: list[int] = []
            if changes.role is not None and changes.role != user.role:
                if changes.role == "admin":
                    self._check_proof(acting, proof, "somebody's role to administrator")
                user.role = meta["role"] = changes.role
            if changes.status is not None and changes.status != user.status:
                user.status = meta["status"] = changes.status
                if changes.status == "disabled":
                    ended = await self._revoke_sessions(session, user_id, except_session_id=None)
                else:
                    attempts.clear(user)
            if "llm_daily_token_limit" in provided and changes.llm_daily_token_limit != user.llm_daily_token_limit:
                user.llm_daily_token_limit = meta["llm_daily_token_limit"] = changes.llm_daily_token_limit
            if meta:
                self._audit(session, "admin.user_update", admin_id, "user", str(user_id), ip=ip, meta=meta)
        self._end_streams(ended)
        return user

    async def admin_revoke_sessions(self, admin_id: int, user_id: int, *, except_session_id: int | None = None) -> int:
        async with self._db.write_session() as session:
            await self._require_user(session, user_id)
            ended = await self._revoke_sessions(session, user_id, except_session_id=except_session_id)
            self._audit(session, "admin.revoke_sessions", admin_id, "user", str(user_id))
        self._end_streams(ended)
        return len(ended)

    async def reset_password(self, user_id: int, *, by: PasswordProof | None = None, ip: str = "") -> PasswordReset:
        """Replace a forgotten password by a temporary one, which the user has to change after signing in.

        Ends the lock, all sessions, open event streams and API tokens of the user and forgets their browsers; data,
        bots and agents stay as they are. ``by`` proves the acting administrator, whose rights are checked again
        inside the transaction and who cannot reset their own password; ``None`` is the operator's command line.
        """
        admin_id = None if by is None else by.user_id
        password = new_temporary_password()
        password_hash = await self._hash(password)
        expires_at = utcnow() + TEMPORARY_PASSWORD_TTL
        async with self._db.write_session() as session:
            users = await self._lock_users(session, User.id.in_({user_id} if admin_id is None else {admin_id, user_id}))
            if admin_id is not None:
                acting = users.get(admin_id)
                if acting is None or acting.role != "admin" or acting.status != "active":
                    raise Forbidden("Administrator rights are required.")
                if user_id == admin_id:
                    raise Conflict("Change your own password on your profile page.", code="cannot_modify_self")
                self._check_proof(acting, by)
            user = users.get(user_id)
            if user is None:
                raise NotFound("User not found.")
            user.password_hash = password_hash
            user.must_change_password = True
            user.temporary_password_expires_at = expires_at
            attempts.clear(user)
            await session.execute(delete(KnownBrowser).where(KnownBrowser.user_id == user_id))
            revoked_sessions = len(await self._revoke_sessions(session, user_id, except_session_id=None))
            revoked_tokens = await self._revoke_tokens(session, user_id)
            meta: dict[str, Any] = {"revoked_sessions": revoked_sessions, "revoked_tokens": revoked_tokens}
            if admin_id is None:
                meta["command_line"] = True
            self._audit(session, "admin.password_reset", admin_id, "user", str(user_id), ip=ip, meta=meta)
        return PasswordReset(
            user=user,
            temporary_password=password,
            expires_at=expires_at,
            revoked_sessions=revoked_sessions,
            revoked_tokens=revoked_tokens,
            closed_streams=self._bus.end_user(user_id),
        )

    async def create_invite(
        self, admin_id: int, note: str = "", expires_in_hours: int = 168, max_uses: int = 1
    ) -> tuple[Invite, str]:
        """Create an invitation for ``max_uses`` accounts. Returns the row and the code, which is never stored."""
        code = new_token(nbytes=18)
        async with self._db.write_session() as session:
            invite = Invite(
                code_hash=hash_token(code),
                note=note,
                created_by=admin_id,
                max_uses=max_uses,
                expires_at=utcnow() + timedelta(hours=expires_in_hours),
            )
            session.add(invite)
            await session.flush()
            self._audit(session, "admin.invite_create", admin_id, "invite", str(invite.id), meta={"accounts": max_uses})
        return invite, code

    async def list_invites(self, *, limit: int, before_id: int | None = None) -> tuple[Sequence[Invite], int | None]:
        async with self._db.read_session() as session:
            return await _page(session, select(Invite), Invite.id, limit, before_id)

    async def list_invite_uses(
        self, invite_id: int, *, limit: int, before_id: int | None = None
    ) -> tuple[Sequence[tuple[InviteUse, User]], int | None]:
        """The accounts made with an invitation, newest first, without those deleted since."""
        statement = (
            select(InviteUse, User).join(User, User.id == InviteUse.user_id).where(InviteUse.invite_id == invite_id)
        )
        if before_id is not None:
            statement = statement.where(InviteUse.id < before_id)
        async with self._db.read_session() as session:
            if await session.get(Invite, invite_id) is None:
                raise NotFound("Invitation not found.")
            rows = (await session.execute(statement.order_by(InviteUse.id.desc()).limit(limit + 1))).all()
        page = [(use, user) for use, user in rows[:limit]]
        return page, page[-1][0].id if len(rows) > limit else None

    async def revoke_invite(self, admin_id: int, invite_id: int) -> None:
        async with self._db.write_session() as session:
            invite = await session.get(Invite, invite_id)
            if invite is None:
                raise NotFound("Invitation not found.")
            if invite.revoked_at is None:
                invite.revoked_at = utcnow()
                self._audit(session, "admin.invite_revoke", admin_id, "invite", str(invite_id))

    async def list_audit(
        self, *, limit: int, before_id: int | None = None, user_id: int | None = None, action: str = ""
    ) -> tuple[Sequence[AuditLog], int | None]:
        """The audit trail, newest first. ``action`` is a part of an action's name, in any case."""
        statement = select(AuditLog)
        if user_id is not None:
            statement = statement.where(AuditLog.user_id == user_id)
        if action:
            statement = statement.where(AuditLog.action.icontains(action, autoescape=True))
        async with self._db.read_session() as session:
            return await _page(session, statement, AuditLog.id, limit, before_id)

    async def usernames(self, user_ids: Iterable[int | None]) -> dict[int | None, str]:
        """User names by id; those of deleted users come from the audit entry of the deletion."""
        wanted = {user_id for user_id in user_ids if user_id is not None}
        async with self._db.read_session() as session:
            users = await session.execute(select(User.id, User.username).where(User.id.in_(wanted)))
            names: dict[int | None, str] = {user_id: username for user_id, username in users}
            if deleted := [str(user_id) for user_id in wanted - names.keys()]:
                entries = await session.scalars(
                    select(AuditLog).where(AuditLog.action == "user.delete", AuditLog.target_id.in_(deleted))
                )
                names |= {int(entry.target_id): entry.meta["username"] for entry in entries if "username" in entry.meta}
        return names

    # --- notifications --------------------------------------------------------------------------

    async def notify(
        self, user_id: int, kind: str, title: str, body: str = "", *, ref_type: str = "", ref_id: str | int = ""
    ) -> Notification:
        """Store a notification and announce it to the user's open streams."""
        async with self._db.write_session() as session:
            notification = Notification(
                user_id=user_id,
                kind=kind[:32],
                title=title[:200],
                body=body,
                ref_type=ref_type[:32],
                ref_id=str(ref_id)[:64],
            )
            session.add(notification)
            await session.flush()
        data = {
            "id": notification.id,
            "kind": notification.kind,
            "title": notification.title,
            "ref_type": notification.ref_type,
            "ref_id": notification.ref_id,
        }
        self._bus.publish(Event(kind="notification", data=data, user_id=user_id))
        return notification

    async def list_notifications(
        self, user_id: int, *, limit: int, before_id: int | None = None, unread_only: bool = False
    ) -> tuple[Sequence[Notification], int | None]:
        statement = select(Notification).where(Notification.user_id == user_id)
        if unread_only:
            statement = statement.where(Notification.read_at.is_(None))
        async with self._db.read_session() as session:
            return await _page(session, statement, Notification.id, limit, before_id)

    async def unread_notifications(self, user_id: int) -> int:
        async with self._db.read_session() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(Notification)
                .where(Notification.user_id == user_id, Notification.read_at.is_(None))
            )
        return int(count or 0)

    async def mark_notifications_read(self, user_id: int, ids: Sequence[int] | None = None) -> int:
        """Mark the given notifications (or all of them) as read. Returns how many changed."""
        statement = (
            update(Notification)
            .where(Notification.user_id == user_id, Notification.read_at.is_(None))
            .values(read_at=utcnow())
        )
        if ids is not None:
            if not ids:
                return 0
            statement = statement.where(Notification.id.in_(ids))
        async with self._db.write_session() as session:
            result = await session.execute(statement)
        return int(getattr(result, "rowcount", 0) or 0)

    # --- audit ----------------------------------------------------------------------------------

    async def audit(
        self,
        action: str,
        user_id: int | None,
        target_type: str = "",
        target_id: str = "",
        *,
        ip: str = "",
        meta: dict[str, Any] | None = None,
    ) -> None:
        """Append an entry to the audit trail (for callers outside this service)."""
        async with self._db.write_session() as session:
            self._audit(session, action, user_id, target_type, target_id, ip=ip, meta=meta)

    @staticmethod
    def _audit(
        session: AsyncSession,
        action: str,
        user_id: int | None,
        target_type: str = "",
        target_id: str = "",
        *,
        ip: str = "",
        meta: dict[str, Any] | None = None,
    ) -> None:
        session.add(
            AuditLog(
                user_id=user_id,
                action=action[:64],
                target_type=target_type[:32],
                target_id=target_id[:64],
                ip=ip[:64],
                meta=meta or {},
            )
        )


async def _page[T](
    session: AsyncSession, statement: Any, id_column: Any, limit: int, before_id: int | None
) -> tuple[Sequence[T], int | None]:
    """Keyset pagination by descending id: fetch one extra row to learn whether more follow."""
    if before_id is not None:
        statement = statement.where(id_column < before_id)
    rows: Sequence[T] = (await session.scalars(statement.order_by(id_column.desc()).limit(limit + 1))).all()
    if len(rows) > limit:
        rows = rows[:limit]
        return rows, int(getattr(rows[-1], id_column.key))
    return rows, None


def csrf_matches(principal: Principal, presented: str | None) -> bool:
    """Constant-time comparison of the presented CSRF token with the session's."""
    if principal.csrf_token is None or not presented:
        return False
    return constant_time_equals(principal.csrf_token, presented)

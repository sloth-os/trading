"""Wrong passwords: counting, locks that grow, browsers that are known, and what the audit log keeps.

Whoever tries passwords must be stopped, but must not be able to keep the owner out. So there are two kinds of
counters with the same rule: one per account for browsers that never signed in to it, and one for each
:class:`~app.db.models.KnownBrowser` (OWASP calls its cookie a device cookie). A lock caused by one of them does not
concern the others, and a right password ends only the counter it was checked against.

The functions work inside the transaction of the caller, who holds the lock on the user's row.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Final

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.addresses import client_network
from app.core.clock import utcnow
from app.core.config import Settings
from app.core.security import hash_token, new_token
from app.db.models import AuditLog, KnownBrowser, User

__all__ = [
    "KNOWN_BROWSER_TTL",
    "LOGIN_FAILED",
    "MAX_BROWSERS_PER_USER",
    "PASSWORD_REFUSED",
    "Counter",
    "clear",
    "count_failure",
    "find_browser",
    "locked_seconds",
    "record_failure",
    "remember_browser",
]

type Counter = User | KnownBrowser

MAX_BROWSERS_PER_USER: Final = 20
#: A browser is forgotten when nobody has signed in there for this long.
KNOWN_BROWSER_TTL: Final = timedelta(days=365)
#: Length of the first, the second and every further lock, in units of ``login_lock_minutes``.
_LOCK_STEPS: Final = (1, 4, 24)

#: Audit actions: a failed sign-in, and a wrong password where a signed-in user had to repeat it.
LOGIN_FAILED: Final = "user.login_failed"
PASSWORD_REFUSED: Final = "user.password_refused"  # noqa: S105 (the name of an action)
#: Failures of one account from one address within this time share an audit entry.
_AUDIT_WINDOW: Final = timedelta(minutes=15)
#: Beyond this many entries in one window, one more collects the rest, so that nobody can fill the database.
_AUDIT_MAX_ENTRIES: Final = 100


# --- counters ---------------------------------------------------------------------------------------


def locked_seconds(counter: Counter) -> float:
    """Seconds until the next attempt is accepted; 0 when it is accepted now."""
    if counter.locked_until is None:
        return 0.0
    return max(0.0, (counter.locked_until - utcnow()).total_seconds())


def count_failure(counter: Counter, settings: Settings) -> int | None:
    """Count one wrong password. Returns the minutes of the lock if it brought one."""
    counter.failed_logins += 1
    if counter.failed_logins < settings.login_max_failures:
        return None
    minutes = settings.login_lock_minutes * _LOCK_STEPS[min(counter.lock_rounds, len(_LOCK_STEPS) - 1)]
    counter.failed_logins = 0
    counter.lock_rounds += 1
    counter.locked_until = utcnow() + timedelta(minutes=minutes)
    return minutes


def clear(counter: Counter) -> None:
    counter.failed_logins = 0
    counter.lock_rounds = 0
    counter.locked_until = None


# --- known browsers ---------------------------------------------------------------------------------


async def find_browser(session: AsyncSession, user_id: int, token: str | None) -> KnownBrowser | None:
    if not token:
        return None
    browser: KnownBrowser | None = await session.scalar(
        select(KnownBrowser).where(KnownBrowser.token_hash == hash_token(token), KnownBrowser.user_id == user_id)
    )
    return browser


async def remember_browser(session: AsyncSession, user_id: int, token: str | None) -> tuple[KnownBrowser, str]:
    """After a sign-in: the browser's row and the new value of its cookie, of which only the hash is stored.

    The value changes with every sign-in, for all users of the browser. Whoever planted a cookie in somebody else's
    browser, or copied an old one, holds a value that means nothing.
    """
    fresh = new_token()
    browser: KnownBrowser | None = None
    if token:
        for row in await session.scalars(select(KnownBrowser).where(KnownBrowser.token_hash == hash_token(token))):
            row.token_hash = hash_token(fresh)
            if row.user_id == user_id:
                browser = row
    now = utcnow()
    if browser is None:
        browser = KnownBrowser(user_id=user_id, token_hash=hash_token(fresh), last_used_at=now)
        session.add(browser)
        await session.flush()
        surplus = await session.scalars(
            select(KnownBrowser.id)
            .where(KnownBrowser.user_id == user_id)
            .order_by(KnownBrowser.last_used_at.desc(), KnownBrowser.id.desc())
            .offset(MAX_BROWSERS_PER_USER)
        )
        await session.execute(delete(KnownBrowser).where(KnownBrowser.id.in_(surplus.all())))
    browser.last_used_at = now
    return browser, fresh


# --- audit ------------------------------------------------------------------------------------------


async def record_failure(session: AsyncSession, action: str, *, user_id: int | None, ip: str) -> None:
    """Note a wrong password in the audit log. The name that was typed is never stored when no account has it:
    people type passwords into that field."""
    now = utcnow()
    entries = (
        await session.scalars(
            select(AuditLog)
            .where(AuditLog.ts >= _window_start(now), AuditLog.action.in_((LOGIN_FAILED, PASSWORD_REFUSED)))
            .order_by(AuditLog.id)
        )
    ).all()
    network = client_network(ip)[:64]
    kind: dict[str, Any] = {} if user_id is not None else {"unknown_name": True}
    entry = next((row for row in entries if (row.action, row.user_id, row.ip) == (action, user_id, network)), None)
    if entry is None and len(entries) >= _AUDIT_MAX_ENTRIES:
        action, user_id, network, kind = LOGIN_FAILED, None, "", {"more_addresses": True}
        entry = next((row for row in entries if "more_addresses" in row.meta), None)
    if entry is None:
        entry = AuditLog(ts=now, action=action, user_id=user_id, ip=network, meta={**kind, "attempts": 0})
        session.add(entry)
    entry.meta = {
        **entry.meta,
        "attempts": entry.meta["attempts"] + 1,
        "last_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
    }


def _window_start(now: datetime) -> datetime:
    return now - (now - datetime.min.replace(tzinfo=now.tzinfo)) % _AUDIT_WINDOW

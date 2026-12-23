"""Give a user a temporary password from the command line of the server.

For operators whose only administrator forgot the password; administrators use Administration, Users instead.
The server may keep running. The temporary password goes to standard output and nowhere else, everything else
that is worth knowing to standard error. The user has to choose a new password after signing in; all their
sessions and API tokens end and their browsers are forgotten, their data, bots and agents stay as they are.

Usage::

    uv run python scripts/reset_password.py <username> [--data-dir DIR]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from app.api.migrations import UnusableDatabase, open_existing_database
from app.core.config import Settings
from app.core.errors import NotFound
from app.core.events import EventBus
from app.db.postgres import DatabaseUnavailable
from app.identity.service import IdentityService, PasswordReset


async def reset_password(settings: Settings, username: str) -> PasswordReset:
    db = await open_existing_database(settings)
    try:
        # The streams of a running server are not on this bus; the server ends them when it checks their session.
        identity = IdentityService(db, lambda: settings, EventBus())
        user = await identity.find_user(username)
        return await identity.reset_password(user.id)
    finally:
        await db.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("username", help="user name of the account (not the display name)")
    parser.add_argument("--data-dir", type=Path, help="data directory (default: SQ_DATA_DIR)")
    args = parser.parse_args(argv)
    settings = Settings() if args.data_dir is None else Settings(data_dir=args.data_dir)
    try:
        reset = asyncio.run(reset_password(settings, args.username))
    except NotFound:
        print(f"error: there is no user named {args.username!r}", file=sys.stderr)
        return 1
    except UnusableDatabase as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (DatabaseUnavailable, SQLAlchemyError, OSError) as exc:
        print(f"error: the database cannot be used: {exc}", file=sys.stderr)
        return 1
    print(
        f"temporary password of {reset.user.username} (valid until {reset.expires_at:%Y-%m-%d %H:%M} UTC, shown only "
        f"now); ended {reset.revoked_sessions} sessions and {reset.revoked_tokens} API tokens:",
        file=sys.stderr,
        flush=True,
    )
    print(reset.temporary_password)
    if reset.user.status != "active":
        print("this account is disabled: an administrator has to enable it before it can sign in", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

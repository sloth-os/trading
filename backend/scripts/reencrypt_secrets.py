"""Encrypt the stored model keys again after the master key was changed.

Three steps: put the new key in front of the old one in SQ_SECRET_KEY (separated by a comma) and restart the server;
run this; remove the old key and restart. It uses the same settings as the server, which may keep running. It can be
interrupted and repeated. It prints how many secrets it changed, never a secret.

Usage::

    uv run python scripts/reencrypt_secrets.py [--data-dir DIR]

The exit status is 0 when every secret is encrypted with the newest key, so that the old one can be removed.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from app.ai.key_change import KeyChange, reencrypt_secrets
from app.api.migrations import UnusableDatabase, open_existing_database
from app.core.config import Settings
from app.core.security import SecretBox, load_secret_keys
from app.db.postgres import DatabaseUnavailable


async def run(settings: Settings) -> tuple[KeyChange, int]:
    db = await open_existing_database(settings)
    try:
        keys = load_secret_keys(settings, create=False)
        return await reencrypt_secrets(db, SecretBox(keys)), len(keys)
    finally:
        await db.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, help="data directory (default: SQ_DATA_DIR)")
    args = parser.parse_args(argv)
    settings = Settings() if args.data_dir is None else Settings(data_dir=args.data_dir)
    try:
        result, keys = asyncio.run(run(settings))
    except UnusableDatabase as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ValueError:  # the text of the original would quote what was configured
        print("error: SQ_SECRET_KEY is missing or holds something that is not a key", file=sys.stderr)
        return 1
    except (DatabaseUnavailable, SQLAlchemyError, OSError) as exc:
        print(f"error: the database cannot be used: {exc}", file=sys.stderr)
        return 1
    print(f"encrypted again: {result.changed}, already under the newest key: {result.unchanged}")
    if result.unreadable:
        print(
            f"error: {result.unreadable} stored secrets cannot be opened with any of the {keys} configured keys; keep "
            "the old keys, add the one that is missing and run this again",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

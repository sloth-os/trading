"""Back up and restore a SQLite deployment: the database and the generated key file.

``create`` takes a consistent copy while the server runs (SQLite online backup API, never a copy of the live
file), verifies it and stores the key file next to it. ``restore`` puts a backup into a data directory that
has no database yet; the server must be stopped. Every file is created with mode 0600 and every directory with
0700. PostgreSQL deployments use the PostgreSQL tools instead.

When the encryption key comes from ``SQ_SECRET_KEY`` there is no key file: keep that value with the
deployment configuration, apart from the database backups.

Usage::

    uv run python scripts/backup.py create  <backup root> [--data-dir DIR]
    uv run python scripts/backup.py restore <backup dir>  [--data-dir DIR]
"""

from __future__ import annotations

import argparse
import contextlib
import os
import shutil
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import make_url

from app.core.config import ConfigurationError, Settings

DATABASE_NAME = "slothquant.db"
KEY_NAME = "secret.key"
LOCK_NAME = "server.lock"


class BackupError(Exception):
    """The backup or restore cannot be done; the message says why."""


def database_path(settings: Settings) -> Path:
    url = make_url(settings.resolved_database_url)
    if url.get_backend_name() != "sqlite" or not url.database:
        raise BackupError("this deployment does not use a SQLite file: back up the database with its own tools")
    return Path(url.database)


def _verify(path: Path) -> None:
    with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as connection:
        result = connection.execute("PRAGMA integrity_check").fetchone()
    if result is None or result[0] != "ok":
        raise BackupError(f"{path} failed the integrity check")


def _create_private(target: Path) -> int:
    """Create a file that only its owner may read or write, and return its descriptor."""
    return os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)


def _copy_private(source: Path, target: Path) -> None:
    with open(source, "rb") as original, os.fdopen(_create_private(target), "wb") as copy:
        shutil.copyfileobj(original, copy)


def create_backup(settings: Settings, root: Path, *, now: datetime | None = None) -> Path:
    """Copy the database (and the key file when there is one) into a new directory under ``root``."""
    source = database_path(settings)
    if not source.is_file():
        raise BackupError(f"no database at {source}")
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    target_dir = root / f"slothquant-{stamp}"
    root.mkdir(parents=True, exist_ok=True)
    try:
        target_dir.mkdir(mode=0o700)
    except FileExistsError as exc:
        raise BackupError(f"{target_dir} already exists") from exc
    target = target_dir / DATABASE_NAME
    try:
        os.close(_create_private(target))  # SQLite would create it with the permissions of the umask
        with (
            contextlib.closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as live,
            contextlib.closing(sqlite3.connect(target)) as copy,
        ):
            live.backup(copy)
            # The copy inherits WAL mode; as a backup it should be one self-contained file.
            copy.execute("PRAGMA journal_mode=DELETE")
        _verify(target)
        key = Path(settings.data_dir) / KEY_NAME
        if key.is_file():
            _copy_private(key, target_dir / KEY_NAME)
    except BaseException:
        shutil.rmtree(target_dir, ignore_errors=True)
        raise
    return target_dir


def _server_is_running(data_dir: Path) -> bool:
    lock = data_dir / LOCK_NAME
    if not lock.is_file():
        return False
    import fcntl

    with open(lock, "a", encoding="ascii") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(handle, fcntl.LOCK_UN)
    return False


def restore_backup(settings: Settings, backup_dir: Path) -> Path:
    """Put a backup into the data directory. Existing data is never overwritten."""
    source = backup_dir / DATABASE_NAME
    if not source.is_file():
        raise BackupError(f"{backup_dir} holds no {DATABASE_NAME}")
    _verify(source)
    target = database_path(settings)
    data_dir = Path(settings.data_dir)
    if _server_is_running(data_dir):
        raise BackupError(f"a server is running on {data_dir}: stop it first")
    leftovers = [path for path in (target, Path(f"{target}-wal"), Path(f"{target}-shm")) if path.exists()]
    if leftovers:
        raise BackupError(f"{leftovers[0]} exists: restore into an empty data directory (move the old data away)")
    key_source, key_target = backup_dir / KEY_NAME, data_dir / KEY_NAME
    if key_source.is_file() and key_target.exists() and key_source.read_bytes() != key_target.read_bytes():
        raise BackupError(f"{key_target} differs from the key in the backup: move it away first")
    data_dir.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    _copy_private(source, target)
    if key_source.is_file() and not key_target.exists():
        _copy_private(key_source, key_target)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, argument, help_text in (
        ("create", "root", "directory that receives one sub-directory per backup"),
        ("restore", "backup", "a directory written by `create`"),
    ):
        command = commands.add_parser(name)
        command.add_argument(argument, type=Path, help=help_text)
        command.add_argument("--data-dir", type=Path, help="data directory (default: SQ_DATA_DIR)")
    args = parser.parse_args(argv)
    settings = Settings() if args.data_dir is None else Settings(data_dir=args.data_dir)
    try:
        if args.command == "create":
            written = create_backup(settings, args.root)
            has_key = (written / KEY_NAME).is_file()
            print(f"backup written to {written}")
            if not has_key:
                print("no key file in the data directory: keep the SQ_SECRET_KEY value with your configuration")
        else:
            print(f"restored {restore_backup(settings, args.backup)}; start the server to apply pending migrations")
    except (BackupError, ConfigurationError, sqlite3.Error, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    os.umask(0o077)  # `docker compose exec` starts programs with 0: everybody could write to the new directories
    raise SystemExit(main())

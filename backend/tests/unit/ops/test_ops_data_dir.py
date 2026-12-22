"""What the server writes into its data directory is readable by its own user only."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.core.config import Settings
from app.main import create_app

pytestmark = pytest.mark.skipif(os.name != "posix", reason="file modes are a POSIX feature")


@pytest.fixture
def common_umask() -> Iterator[None]:
    """The umask of an ordinary login: new files are readable by everyone unless the program says otherwise."""
    previous = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(previous)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.usefixtures("common_umask")
@pytest.mark.parametrize("prepared", [False, True])
async def test_the_database_and_the_key_are_private(tmp_path: Path, prepared: bool) -> None:
    data_dir = tmp_path / "data"
    if prepared:  # an operator's directory (a mounted volume): its own mode is not changed
        data_dir.mkdir(mode=0o755)
    settings = Settings(
        _env_file=None,
        env="test",
        data_dir=data_dir,
        market_data_mode="synthetic",
        scheduler_enabled=False,
        market_poller_enabled=False,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        assert _mode(data_dir) == (0o755 if prepared else 0o700)
        files = {path.name: _mode(path) for path in data_dir.iterdir()}
    assert {"slothquant.db", "secret.key"} <= set(files)
    assert files == dict.fromkeys(files, 0o600)

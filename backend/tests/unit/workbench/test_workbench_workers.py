"""The worker processes of a search end with the server, however it ends, and not before it."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
from pathlib import Path

from app.workbench.data import RunData
from app.workbench.workers import SharedDataExecutor

_SERVER = """
import os
from concurrent.futures import wait
from app.workbench.data import RunData
from app.workbench.workers import SharedDataExecutor

if __name__ == "__main__":
    pool = SharedDataExecutor(2, RunData({}, (), {}, None, ()))
    workers = {pool.submit(os.getpid).result()}
    print(*workers, flush=True)
    os.kill(os.getpid(), 9)
"""


def test_workers_end_when_the_server_is_killed(tmp_path: Path) -> None:
    script = tmp_path / "server.py"
    script.write_text(_SERVER)
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(path for path in sys.path if path)}
    server = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True, env=environment)
    assert server.stdout is not None
    worker = int(server.stdout.readline())
    assert server.wait(timeout=30) == -signal.SIGKILL
    try:
        # The workers share the server's output: it ends when the last of them has gone.
        server.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.kill(worker, signal.SIGKILL)
        raise


def test_ctrl_c_in_the_terminal_of_the_server_is_left_to_the_server() -> None:
    """The terminal sends the signal to the workers as well. One that ended by itself would leave a canceled search
    instead of one that is repeated after the next start."""
    pool = SharedDataExecutor(1, RunData({}, (), {}, None, ()))
    try:
        worker = pool.submit(os.getpid).result(timeout=60)
        assert pool.submit(os.kill, worker, signal.SIGINT).exception(timeout=60) is None
        assert pool.submit(os.getpid).result(timeout=60) == worker
    finally:
        pool.terminate()

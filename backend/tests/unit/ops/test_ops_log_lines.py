"""Log lines: one record is one line, whatever text ends up in it, and secrets are masked."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator

import pytest

from app.core.logging import setup_logging

FORGED = "/x\n2026-01-01 00:00:00 INFO    app.identity: admin signed in\r\x1b[2J\u2028next\x85end"


@pytest.fixture
def restored_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        yield
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)


def _capture(json_logs: bool) -> io.StringIO:
    setup_logging("INFO", json_logs)
    stream = io.StringIO()
    handler = logging.getLogger().handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    handler.setStream(stream)
    return stream


@pytest.mark.usefixtures("restored_logging")
@pytest.mark.parametrize("json_logs", [False, True])
def test_text_in_a_message_cannot_forge_a_log_line(json_logs: bool) -> None:
    stream = _capture(json_logs)
    logging.getLogger("app.test").warning("unhandled error %s", FORGED)
    written = stream.getvalue()
    assert len(written.rstrip("\n").splitlines()) == 1
    assert "\x1b" not in written and "admin signed in" in written
    if json_logs:
        assert json.loads(written)["msg"] == f"unhandled error {FORGED}"


@pytest.mark.usefixtures("restored_logging")
def test_a_traceback_keeps_its_lines_but_not_control_characters() -> None:
    stream = _capture(json_logs=False)
    try:
        raise ValueError("bad \x1b[31m value sk-abcdef1234567890abcdef\n2026-01-01 00:00:00 INFO    app: forged")
    except ValueError:
        logging.getLogger("app.test").exception("failed")
    written = stream.getvalue()
    assert "Traceback" in written and len(written.splitlines()) > 3
    assert "\x1b" not in written and "1234567890abcdef" not in written
    assert all(line.startswith("    ") for line in written.splitlines()[1:])

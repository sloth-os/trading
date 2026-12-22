"""Logging setup: secrets are masked, and text inside a record cannot forge another one."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

_SECRET_PATTERNS = [
    re.compile(r"(sk-[A-Za-z0-9_\-]{6})[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(sqt_[A-Za-z0-9_\-]{4})[A-Za-z0-9_\-]{8,}"),
    re.compile(r"((?:authorization|x-api-key|api[-_]?key)\"?\s*[:=]\s*\"?(?:bearer\s+)?)[^\s\",}]{8,}", re.I),
]

#: Characters that start a new line or steer a terminal or its text direction.
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")
_TRACEBACK_INDENT = "    "


def _escape_controls(text: str) -> str:
    """Control characters as ``\\uXXXX``, which is also how JSON spells them."""
    return _CONTROL_CHARACTERS.sub(lambda m: f"\\u{ord(m.group()):04x}", text)


def redact(text: str) -> str:
    """Mask anything that looks like an API key or bearer token."""
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda m: m.group(1) + "***", text)
    return text


class _RedactingFormatter(logging.Formatter):
    """One line per record. A traceback follows on indented lines, so that its text is not taken for a record."""

    def formatMessage(self, record: logging.LogRecord) -> str:
        return _escape_controls(super().formatMessage(record))

    def formatException(self, ei: Any) -> str:
        lines = super().formatException(ei).splitlines()
        return "\n".join(_TRACEBACK_INDENT + _escape_controls(line) for line in lines)

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return redact(_escape_controls(json.dumps(payload, ensure_ascii=False)))


def setup_logging(level: str = "INFO", json_logs: bool = False) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(
        _JsonFormatter() if json_logs else _RedactingFormatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    # The SDK HTTP clients log request lines at INFO; keep them out of normal logs.
    for noisy in ("httpx", "httpx2", "httpcore", "httpcore2", "openai", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

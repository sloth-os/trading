"""Write the OpenAPI document of the API to ``backend/openapi.json``.

The application is built but never started: no database, no services, no network. The output is
deterministic (sorted keys) so that it can be checked in and compared in CI.

Usage: ``uv run python scripts/export_openapi.py [--check] [output path]``
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.core.config import Settings
from app.main import create_app

DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "openapi.json"


def render() -> str:
    # Explicit settings: the document must not depend on the environment of whoever runs the script.
    settings = Settings(_env_file=None, env="prod", static_dir="", docs_enabled=False)
    return json.dumps(create_app(settings).openapi(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true", help="fail when the file on disk is out of date")
    args = parser.parse_args(argv)
    document = render()
    if args.check:
        current = args.output.read_text(encoding="utf-8") if args.output.exists() else ""
        if current != document:
            print(f"{args.output} is out of date: run scripts/export_openapi.py", file=sys.stderr)
            return 1
        return 0
    args.output.write_text(document, encoding="utf-8")
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Generates ``docs/design/01a-schema-reference.md`` from the ORM models.

Run from ``backend/``::

    uv run python scripts/gen_schema_doc.py
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import Table

import app.db.models  # noqa: F401  (registers every table)
from app.db.base import Base

OUT = Path(__file__).resolve().parents[2] / "docs" / "design" / "01a-schema-reference.md"

GROUPS: dict[str, str] = {
    "identity": "Identity",
    "llm": "LLM providers and usage",
    "market": "Market data",
    "sim": "Simulator",
    "quant": "Quant workbench",
    "ai": "AI features",
    "jobs": "Jobs",
}


def _type_name(column: object) -> str:
    type_ = column.type  # type: ignore[attr-defined]
    name = type(type_).__name__
    length = getattr(type_, "length", None)
    return f"{name}({length})" if length else name


def _table_section(table: Table) -> list[str]:
    lines = [f"### `{table.name}`", ""]
    doc = (table.info.get("doc") or "").strip()
    if doc:
        lines += [doc, ""]
    lines += ["| Column | Type | Null | Notes |", "|---|---|---|---|"]
    for column in table.columns:
        notes: list[str] = []
        if column.primary_key:
            notes.append("primary key")
        for fk in column.foreign_keys:
            rule = f", on delete {fk.ondelete.lower()}" if fk.ondelete else ""
            notes.append(f"→ `{fk.target_fullname}`{rule}")
        if column.unique:
            notes.append("unique")
        if column.index:
            notes.append("indexed")
        lines.append(
            f"| `{column.name}` | {_type_name(column)} | {'yes' if column.nullable else 'no'} | {'; '.join(notes)} |"
        )
    extras: list[str] = []
    for constraint in sorted(table.constraints, key=lambda c: str(c.name)):
        if type(constraint).__name__ == "UniqueConstraint":
            cols = ", ".join(f"`{c.name}`" for c in constraint.columns)  # type: ignore[attr-defined]
            extras.append(f"unique ({cols})")
    for index in sorted(table.indexes, key=lambda i: str(i.name)):
        if len(index.columns) > 1:
            cols = ", ".join(f"`{c.name}`" for c in index.columns)
            extras.append(f"index ({cols})")
    if extras:
        lines += ["", "Constraints and indexes: " + "; ".join(extras) + "."]
    lines.append("")
    return lines


def main() -> None:
    by_module: dict[str, list[Table]] = {key: [] for key in GROUPS}
    for mapper in Base.registry.mappers:
        module = mapper.class_.__module__.rsplit(".", 1)[-1]
        table = mapper.local_table
        if isinstance(table, Table):
            table.info.setdefault("doc", (mapper.class_.__doc__ or "").strip().split("\n\n")[0])
            by_module.setdefault(module, []).append(table)
    out = [
        "# Schema Reference",
        "",
        "Generated from the ORM models by `backend/scripts/gen_schema_doc.py` — do not edit by hand.",
        "`01-data-model.md` explains the concepts; where the two differ, this file is authoritative.",
        "",
        "Conventions: `DecimalText` columns hold exact decimals as text; `UTCDateTime` columns are UTC instants;",
        "columns ending in `_ts` are world time, columns ending in `_at` are wall time.",
        "",
    ]
    total = 0
    for module, title in GROUPS.items():
        tables = sorted(by_module.get(module, []), key=lambda t: t.name)
        if not tables:
            continue
        out += [f"## {title}", ""]
        for table in tables:
            out += _table_section(table)
            total += 1
    OUT.write_text("\n".join(out).rstrip() + "\n")
    print(f"wrote {OUT} ({total} tables)")


if __name__ == "__main__":
    main()

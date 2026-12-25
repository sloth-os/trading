"""Administrator-editable settings.

A small set of settings (registration mode, per-user limits, defaults) can be changed at run time. The
overrides live in the ``app_settings`` table and are layered over the server configuration:
:meth:`RuntimeSettings.effective` returns a :class:`~app.core.config.Settings` copy with them applied, so
callers read ``ctx.runtime.effective().max_accounts_per_user`` exactly like a configured value.

An override wins over the configuration until it is removed, also after a restart with another configuration.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select

from app.core.config import Settings
from app.core.money import D
from app.db.models import AppSetting
from app.db.session import Database
from app.identity.schemas import RuntimeSettingsUpdate

__all__ = ["EDITABLE_SETTINGS", "RuntimeSettings"]

log = logging.getLogger(__name__)

#: The settings an administrator may override.
EDITABLE_SETTINGS: tuple[str, ...] = tuple(RuntimeSettingsUpdate.model_fields)


def _same(value: Any, configured: Any) -> bool:
    """Whether a value says what the configuration says. Amounts are texts: "100000.00" is "100000"."""
    if value == configured:
        return True
    try:
        return isinstance(value, str) and D(value) == D(configured)
    except ValueError:  # not amounts
        return False


class RuntimeSettings:
    def __init__(self, base: Settings, db: Database) -> None:
        self._base = base
        self._db = db
        self._overrides: dict[str, Any] = {}
        self._effective = base

    @property
    def base(self) -> Settings:
        """The server configuration without overrides."""
        return self._base

    @property
    def overridden(self) -> list[str]:
        """The settings that differ from the configuration."""
        return sorted(key for key, value in self._overrides.items() if not _same(value, getattr(self._base, key)))

    def effective(self) -> Settings:
        """The configuration with the administrator's overrides applied (cached, cheap to call)."""
        return self._effective

    async def load(self) -> None:
        """Read the stored overrides when the server starts, and name them in its log: whoever changes the
        configuration has to know that it does not apply to them. Unknown or invalid rows are ignored."""
        async with self._db.read_session() as session:
            rows = (await session.scalars(select(AppSetting).where(AppSetting.key.in_(EDITABLE_SETTINGS)))).all()
        self._apply({row.key: row.value for row in rows})
        if self.overridden:
            values = ", ".join(f"{key}={self._overrides[key]}" for key in self.overridden)
            log.info("settings changed by an administrator win over the configuration: %s", values)

    async def update(self, changes: dict[str, Any], *, updated_by: int | None) -> None:
        """Store overrides. ``None`` and the value of the configuration remove the override: the setting then follows
        the configuration again. ``changes`` must already be validated (keys from :data:`EDITABLE_SETTINGS`)."""
        unknown = set(changes) - set(EDITABLE_SETTINGS)
        if unknown:
            raise ValueError(f"settings that cannot be changed at run time: {sorted(unknown)}")
        changes = {key: None if _same(value, getattr(self._base, key)) else value for key, value in changes.items()}
        async with self._db.write_session() as session:
            for key, value in changes.items():
                row = await session.get(AppSetting, key)
                if value is None:
                    if row is not None:
                        await session.delete(row)
                elif row is None:
                    session.add(AppSetting(key=key, value=value, updated_by=updated_by))
                else:
                    row.value = value
                    row.updated_by = updated_by
        merged = dict(self._overrides)
        for key, value in changes.items():
            if value is None:
                merged.pop(key, None)
            else:
                merged[key] = value
        self._apply(merged)

    def _apply(self, overrides: dict[str, Any]) -> None:
        valid: dict[str, Any] = {}
        for key, value in overrides.items():
            try:
                RuntimeSettingsUpdate.model_validate({key: value})
            except ValueError:
                continue
            valid[key] = value
        self._overrides = valid
        self._effective = self._base.model_copy(update=valid) if valid else self._base

"""The strategy library: a user's strategies with an immutable version for every spec change."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.db.models import User
from app.db.models.quant import Strategy, StrategyVersion
from app.db.session import Database
from app.marketdata.api import MarketData
from app.quant import Issue, get_template
from app.workbench.common import InvalidStrategy, check_spec_in_thread, known_symbols

__all__ = [
    "VERSION_SOURCES",
    "GalleryEntry",
    "SavedStrategy",
    "StrategyService",
    "StrategyUpdate",
    "VersionSource",
    "normalize_tags",
]

VersionSource = Literal["user", "ai", "template", "fork", "optimizer"]
VERSION_SOURCES: Final[tuple[str, ...]] = ("user", "ai", "template", "fork", "optimizer")
Visibility = Literal["private", "public"]

MAX_TAGS: Final = 10
MAX_TAG_LENGTH: Final = 24
MAX_NAME_LENGTH: Final = 100
MAX_DESCRIPTION_LENGTH: Final = 2000
MAX_NOTE_LENGTH: Final = 300


@dataclass(frozen=True, slots=True)
class SavedStrategy:
    """A stored strategy and the validation warnings of the spec that was saved."""

    strategy: Strategy
    issues: list[Issue] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class StrategyUpdate:
    """Fields to change; ``None`` leaves a field alone. A different ``spec`` creates a version."""

    name: str | None = None
    description: str | None = None
    spec: Mapping[str, Any] | None = None
    tags: Sequence[str] | None = None
    visibility: Visibility | None = None
    archived: bool | None = None
    note: str = ""
    source: VersionSource = "user"


@dataclass(frozen=True, slots=True)
class GalleryEntry:
    """What the public gallery shows of a shared strategy: the idea, never the owner's account data."""

    id: int
    name: str
    description: str
    author: str
    tags: list[str]
    version: int
    spec: dict[str, Any]
    updated_at: Any


def normalize_tags(tags: Sequence[str]) -> list[str]:
    """Lower-case, trimmed, de-duplicated tags in their given order."""
    out: list[str] = []
    for raw in tags:
        tag = " ".join(str(raw).lower().split())
        if not tag:
            continue
        if len(tag) > MAX_TAG_LENGTH:
            raise ValidationFailed(f"A tag has at most {MAX_TAG_LENGTH} characters.", code="invalid_tags")
        if tag not in out:
            out.append(tag)
    if len(out) > MAX_TAGS:
        raise ValidationFailed(f"A strategy has at most {MAX_TAGS} tags.", code="invalid_tags")
    return out


def _name(value: str) -> str:
    name = " ".join(value.split())
    if not 1 <= len(name) <= MAX_NAME_LENGTH:
        raise ValidationFailed(f"A strategy name has 1 to {MAX_NAME_LENGTH} characters.", code="invalid_name")
    return name


def _description(value: str) -> str:
    text = value.strip()
    if len(text) > MAX_DESCRIPTION_LENGTH:
        raise ValidationFailed(
            f"A description has at most {MAX_DESCRIPTION_LENGTH} characters.", code="invalid_description"
        )
    return text


class StrategyService:
    def __init__(self, db: Database, market_data: MarketData, settings_provider: Callable[[], Settings]) -> None:
        self._db = db
        self._market_data = market_data
        self._settings = settings_provider

    # ------------------------------------------------------------------ validation

    async def validate(self, spec: Mapping[str, Any]) -> tuple[dict[str, Any] | None, list[Issue]]:
        """``spec`` as it would be stored, ``None`` when it has errors, and every issue of it, including symbols the
        platform has no data for. Stores nothing."""
        try:
            return await self._checked(spec)
        except InvalidStrategy as error:
            return None, error.issues

    async def _checked(self, spec: Mapping[str, Any]) -> tuple[dict[str, Any], list[Issue]]:
        """``spec`` as it is stored (defaults filled in, empty values left out) and its warnings."""
        parsed, warnings = await check_spec_in_thread(spec, await known_symbols(self._market_data, spec))
        return parsed.model_dump(mode="json", exclude_none=True), warnings

    # ------------------------------------------------------------------ reads

    @staticmethod
    async def _owned(session: AsyncSession, user_id: int, strategy_id: int) -> Strategy:
        row = await session.get(Strategy, strategy_id)
        if row is None or row.user_id != user_id:
            raise NotFound("Strategy not found.", code="strategy_not_found")
        return row

    async def get(self, user_id: int, strategy_id: int) -> Strategy:
        async with self._db.read_session() as session:
            return await self._owned(session, user_id, strategy_id)

    async def list_strategies(
        self,
        user_id: int,
        *,
        archived: bool | None = False,
        tag: str | None = None,
        query: str | None = None,
        limit: int = 50,
        before_id: int | None = None,
    ) -> tuple[list[Strategy], int | None]:
        """The user's strategies, newest first. ``archived=None`` lists archived ones too."""
        statement = select(Strategy).where(Strategy.user_id == user_id)
        if archived is not None:
            statement = statement.where(Strategy.archived.is_(archived))
        async with self._db.read_session() as session:
            rows = await self._page(session, statement, tag=tag, query=query, limit=limit, before_id=before_id)
        return rows[:limit], rows[limit - 1].id if len(rows) > limit else None

    @staticmethod
    async def _page(
        session: AsyncSession,
        statement: Any,
        *,
        tag: str | None,
        query: str | None,
        limit: int,
        before_id: int | None,
    ) -> list[Strategy]:
        """Up to ``limit + 1`` rows. Tags live in a JSON column, so the tag filter runs here in pages."""
        if query:
            statement = statement.where(Strategy.name.icontains(query.strip(), autoescape=True))
        wanted = None if not tag else " ".join(tag.lower().split())
        rows: list[Strategy] = []
        cursor = before_id
        while len(rows) <= limit:
            page = statement if cursor is None else statement.where(Strategy.id < cursor)
            batch = list(await session.scalars(page.order_by(Strategy.id.desc()).limit(limit + 1)))
            rows.extend(row for row in batch if wanted is None or wanted in row.tags)
            if len(batch) <= limit:
                break
            cursor = batch[-1].id
        return rows[: limit + 1]

    async def versions(
        self, user_id: int, strategy_id: int, *, limit: int = 50, before_id: int | None = None
    ) -> tuple[list[StrategyVersion], int | None]:
        """The spec history, newest first. The cursor position is a version number."""
        async with self._db.read_session() as session:
            await self._owned(session, user_id, strategy_id)
            statement = select(StrategyVersion).where(StrategyVersion.strategy_id == strategy_id)
            if before_id is not None:
                statement = statement.where(StrategyVersion.version < before_id)
            rows = list(await session.scalars(statement.order_by(StrategyVersion.version.desc()).limit(limit + 1)))
        return rows[:limit], rows[limit - 1].version if len(rows) > limit else None

    async def version(self, user_id: int, strategy_id: int, version: int | None = None) -> StrategyVersion:
        """One version of an owned strategy (the current one when ``version`` is ``None``)."""
        async with self._db.read_session() as session:
            strategy = await self._owned(session, user_id, strategy_id)
            row = await session.scalar(
                select(StrategyVersion).where(
                    StrategyVersion.strategy_id == strategy_id,
                    StrategyVersion.version == (strategy.version if version is None else version),
                )
            )
        if row is None:
            raise NotFound("Strategy version not found.", code="strategy_version_not_found")
        return row

    async def gallery(
        self, *, tag: str | None = None, query: str | None = None, limit: int = 50, before_id: int | None = None
    ) -> tuple[list[GalleryEntry], int | None]:
        """Strategies their owners made public, newest first, in a reduced projection."""
        statement = select(Strategy).where(Strategy.visibility == "public", Strategy.archived.is_(False))
        async with self._db.read_session() as session:
            rows = await self._page(session, statement, tag=tag, query=query, limit=limit, before_id=before_id)
            owners = {row.user_id for row in rows}
            authors: dict[int, str] = {}
            if owners:
                people = await session.execute(
                    select(User.id, User.display_name, User.username).where(User.id.in_(owners))
                )
                authors = {uid: display.strip() or username for uid, display, username in people}
        entries = [
            GalleryEntry(
                id=row.id,
                name=row.name,
                description=row.description,
                author=authors.get(row.user_id, ""),
                tags=list(row.tags),
                version=row.version,
                spec=dict(row.spec),
                updated_at=row.updated_at,
            )
            for row in rows[:limit]
        ]
        return entries, rows[limit - 1].id if len(rows) > limit else None

    # ------------------------------------------------------------------ writes

    async def _insert(
        self,
        user_id: int,
        *,
        name: str,
        description: str,
        spec: dict[str, Any],
        tags: list[str],
        visibility: str,
        source: str,
        note: str,
        forked_from_id: int | None = None,
        tries: int = 0,
    ) -> Strategy:
        limit = self._settings().max_strategies_per_user
        async with self._db.write_session() as session:
            count = await session.scalar(select(func.count()).select_from(Strategy).where(Strategy.user_id == user_id))
            if (count or 0) >= limit:
                raise Conflict(
                    f"The strategy library is full ({limit} strategies). Delete one first.",
                    code="strategy_limit_reached",
                    details={"limit": limit},
                )
            row = Strategy(
                user_id=user_id,
                name=name,
                description=description,
                spec=spec,
                version=1,
                visibility=visibility,
                forked_from_id=forked_from_id,
                tags=tags,
                tries=tries,
            )
            session.add(row)
            await session.flush()
            session.add(
                StrategyVersion(strategy_id=row.id, version=1, spec=spec, note=note[:MAX_NOTE_LENGTH], source=source)
            )
            await session.flush()
            await session.refresh(row)
            session.expunge(row)
        return row

    async def create(
        self,
        user_id: int,
        spec: Mapping[str, Any],
        *,
        name: str | None = None,
        description: str | None = None,
        tags: Sequence[str] = (),
        visibility: Visibility = "private",
        source: VersionSource = "user",
        note: str = "",
        tries: int = 0,
    ) -> SavedStrategy:
        """Store a new strategy (version 1). Validation errors block; warnings are returned.

        ``tries`` is how often its rules were tried before, when that is known (see :mod:`app.workbench.tries`)."""
        clean, warnings = await self._checked(spec)
        row = await self._insert(
            user_id,
            name=_name(name if name is not None else clean["name"]),
            description=_description(description if description is not None else clean.get("description", "")),
            spec=clean,
            tags=normalize_tags(tags),
            visibility=visibility,
            source=source,
            note=note,
            tries=tries,
        )
        return SavedStrategy(row, warnings)

    async def create_from_template(
        self, user_id: int, key: str, *, name: str | None = None, tags: Sequence[str] = ()
    ) -> SavedStrategy:
        try:
            template = get_template(key)
        except KeyError:
            raise NotFound("Strategy template not found.", code="template_not_found") from None
        return await self.create(
            user_id,
            template.spec.model_dump(mode="json", exclude_none=True),
            name=name or template.title,
            description=template.summary,
            tags=tags or (template.category,),
            source="template",
            note=f"From the template {template.title}.",
        )

    async def update(self, user_id: int, strategy_id: int, changes: StrategyUpdate) -> SavedStrategy:
        """Change a strategy. A spec that differs from the current one becomes the next version."""
        clean: dict[str, Any] | None = None
        warnings: list[Issue] = []
        if changes.spec is not None:
            clean, warnings = await self._checked(changes.spec)
        name = None if changes.name is None else _name(changes.name)
        description = None if changes.description is None else _description(changes.description)
        tags = None if changes.tags is None else normalize_tags(changes.tags)
        async with self._db.write_session() as session:
            row = await self._owned(session, user_id, strategy_id)
            if name is not None:
                row.name = name
            if description is not None:
                row.description = description
            if tags is not None:
                row.tags = tags
            if changes.visibility is not None:
                row.visibility = changes.visibility
            if changes.archived is not None:
                row.archived = changes.archived
            if clean is not None and clean != row.spec:
                row.version += 1
                row.spec = clean
                session.add(
                    StrategyVersion(
                        strategy_id=row.id,
                        version=row.version,
                        spec=clean,
                        note=changes.note[:MAX_NOTE_LENGTH],
                        source=changes.source,
                    )
                )
            await session.flush()
            await session.refresh(row)
            session.expunge(row)
        return SavedStrategy(row, warnings)

    async def add_version(
        self, user_id: int, strategy_id: int, spec: Mapping[str, Any], *, source: VersionSource, note: str = ""
    ) -> SavedStrategy:
        """Save ``spec`` as the next version (used by the strategy builder and the optimizer)."""
        return await self.update(user_id, strategy_id, StrategyUpdate(spec=spec, source=source, note=note))

    async def delete(self, user_id: int, strategy_id: int) -> None:
        """Delete a strategy and its history. Backtests and bots keep their own copy of the spec."""
        async with self._db.write_session() as session:
            await session.delete(await self._owned(session, user_id, strategy_id))

    async def fork(self, user_id: int, strategy_id: int, *, name: str | None = None) -> SavedStrategy:
        """Copy an own strategy, or one from the public gallery, into the user's library.

        The count of tries of the copy begins at zero; the note of its first version names the original."""
        async with self._db.read_session() as session:
            source = await session.get(Strategy, strategy_id)
            if source is None or (source.user_id != user_id and (source.visibility != "public" or source.archived)):
                raise NotFound("Strategy not found.", code="strategy_not_found")
        row = await self._insert(
            user_id,
            name=_name(name if name is not None else f"{source.name} (fork)"[:MAX_NAME_LENGTH]),
            description=source.description,
            spec=dict(source.spec),
            tags=list(source.tags),
            visibility="private",
            source="fork",
            note=f"Forked from “{source.name}” (strategy {source.id}, version {source.version}).",
            forked_from_id=source.id,
        )
        return SavedStrategy(row)

"""The strategy library, its version history and the public gallery."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.deps import Pagination, id_page, rate_limit_user, require_scope
from app.api.routers.quant import Strategies, issues_out
from app.api.schemas.common import Page
from app.api.schemas.quant import (
    ForkIn,
    GalleryStrategyOut,
    StrategyIn,
    StrategyOut,
    StrategyPatch,
    StrategySavedOut,
    StrategyVersionOut,
)
from app.db.models import User
from app.workbench.strategies import SavedStrategy, StrategyUpdate

router = APIRouter(prefix="/strategies", tags=["strategies"])

Tag = Annotated[str | None, Query(max_length=24)]
Search = Annotated[str | None, Query(alias="q", max_length=100)]


def _saved(saved: SavedStrategy) -> StrategySavedOut:
    return StrategySavedOut(**StrategyOut.model_validate(saved.strategy).model_dump(), issues=issues_out(saved.issues))


@router.get("", response_model=Page[StrategyOut])
async def list_strategies(
    user: Annotated[User, require_scope("read")],
    strategies: Strategies,
    page: Pagination,
    archived: Annotated[bool | None, Query(description="Omit for active strategies only.")] = False,
    include_archived: bool = False,
    tag: Tag = None,
    query: Search = None,
) -> Page[StrategyOut]:
    """The caller's strategies, newest first."""
    rows, next_id = await strategies.list_strategies(
        user.id,
        archived=None if include_archived else archived,
        tag=tag,
        query=query,
        limit=page.limit,
        before_id=page.before_id,
    )
    return id_page([StrategyOut.model_validate(row) for row in rows], next_id)


@router.post(
    "",
    response_model=StrategySavedOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def create_strategy(
    body: StrategyIn, user: Annotated[User, require_scope("quant")], strategies: Strategies
) -> StrategySavedOut:
    """Save a strategy from a spec or from a template key.

    A spec with validation errors answers 422 `invalid_strategy`; `details.issues` lists every issue
    with its JSON path. Warnings do not block and are returned in `issues`.
    """
    if body.template is not None:
        saved = await strategies.create_from_template(user.id, body.template, name=body.name, tags=body.tags)
    else:
        assert body.spec is not None
        saved = await strategies.create(
            user.id,
            body.spec,
            name=body.name,
            description=body.description,
            tags=body.tags,
            visibility=body.visibility,
            source=body.source,
            note=body.note,
        )
    return _saved(saved)


@router.get("/public", response_model=Page[GalleryStrategyOut])
async def list_public_strategies(
    user: Annotated[User, require_scope("read")],
    strategies: Strategies,
    page: Pagination,
    tag: Tag = None,
    query: Search = None,
) -> Page[GalleryStrategyOut]:
    """The gallery: strategies their owners chose to share. Fork one to use it."""
    entries, next_id = await strategies.gallery(tag=tag, query=query, limit=page.limit, before_id=page.before_id)
    return id_page([GalleryStrategyOut.model_validate(entry) for entry in entries], next_id)


@router.get("/{strategy_id}", response_model=StrategyOut)
async def get_strategy(
    strategy_id: int, user: Annotated[User, require_scope("read")], strategies: Strategies
) -> StrategyOut:
    return StrategyOut.model_validate(await strategies.get(user.id, strategy_id))


@router.patch("/{strategy_id}", response_model=StrategySavedOut, dependencies=[Depends(rate_limit_user("write"))])
async def update_strategy(
    strategy_id: int, body: StrategyPatch, user: Annotated[User, require_scope("quant")], strategies: Strategies
) -> StrategySavedOut:
    """Change a strategy. A changed spec is validated like a new one and becomes the next version."""
    saved = await strategies.update(
        user.id,
        strategy_id,
        StrategyUpdate(
            name=body.name,
            description=body.description,
            spec=body.spec,
            tags=body.tags,
            visibility=body.visibility,
            archived=body.archived,
            note=body.note,
            source=body.source,
        ),
    )
    return _saved(saved)


@router.delete(
    "/{strategy_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(rate_limit_user("write"))]
)
async def delete_strategy(
    strategy_id: int, user: Annotated[User, require_scope("quant")], strategies: Strategies
) -> Response:
    """Delete a strategy with its history. Its backtests and bots keep their copy of the spec."""
    await strategies.delete(user.id, strategy_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{strategy_id}/versions", response_model=Page[StrategyVersionOut])
async def list_strategy_versions(
    strategy_id: int, user: Annotated[User, require_scope("read")], strategies: Strategies, page: Pagination
) -> Page[StrategyVersionOut]:
    """The spec history, newest first."""
    rows, next_version = await strategies.versions(user.id, strategy_id, limit=page.limit, before_id=page.before_id)
    return id_page([StrategyVersionOut.model_validate(row) for row in rows], next_version)


@router.post(
    "/{strategy_id}/fork",
    response_model=StrategySavedOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def fork_strategy(
    strategy_id: int,
    user: Annotated[User, require_scope("quant")],
    strategies: Strategies,
    body: ForkIn | None = None,
) -> StrategySavedOut:
    """Copy one of the caller's strategies, or a public one, into the caller's library."""
    return _saved(await strategies.fork(user.id, strategy_id, name=None if body is None else body.name))

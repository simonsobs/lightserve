"""
API for adding sources.
"""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Request, status
from lightcurvedb.models.exceptions import SourceNotFoundException
from lightcurvedb.models.source import Source

from lightgest.database import DatabaseBackend
from lightserve.database.catalog import catalog_errors

from .auth import requires

sources_router = APIRouter(prefix="/sources", tags=["Sources"])


@sources_router.put(
    "/",
    summary="Create source",
    description="Create a new source entry. Requires scope lcs:create.",
)
@requires("lcs:create")
async def sources_put(
    request: Request,
    content: Source,
    backend: DatabaseBackend,
) -> UUID:
    with catalog_errors():
        return await backend.sources.create(content)


@sources_router.put(
    "/batch",
    summary="Create a batch of sources",
    description="Create an entire set of sources all at once. Requires lcs:create.",
)
@requires("lcs:create")
async def sources_create(
    request: Request,
    content: list[Source],
    backend: DatabaseBackend,
) -> list[UUID]:
    with catalog_errors():
        return await backend.sources.create_batch(sources=content)


@sources_router.get(
    "/",
    summary="List sources",
    description="Return all sources with basic sky position metadata. Requires scope lcs:read.",
)
@requires("lcs:create")
async def sources_get_list(request: Request, backend: DatabaseBackend) -> list[Source]:
    """
    Get the list of all sources held by the system, along with basic information
    (e.g. their position on sky).
    """

    return await backend.sources.get_all()


@sources_router.delete(
    "/{source_id}",
    summary="Delete source",
    description="Delete a source by identifier. Requires scope lcs:delete.",
)
@requires("lcs:delete")
async def sources_delete(
    request: Request,
    backend: DatabaseBackend,
    source_id: UUID = Path(..., description="Source identifier."),
    fixed_only: bool = False,
):
    if fixed_only:
        with catalog_errors():
            await backend.sources.delete_fixed(source_id)
        return
    try:
        with catalog_errors():
            await backend.sources.delete(source_id=source_id)
    except SourceNotFoundException:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source {source_id} not found",
        )

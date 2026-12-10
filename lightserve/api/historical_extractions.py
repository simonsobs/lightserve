"""Status and retry endpoints for historical forced photometry."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, status
from lightcurvedb.models.historical_extraction import HistoricalExtractionRun
from lightcurvedb.storage.prototype.backend import Backend
from lightcurvedb.storage.prototype.historical_extraction import (
    ProvidesHistoricalExtractionStorage,
)

from lightserve.database import DatabaseBackend

from .auth import requires

historical_extractions_router = APIRouter(
    prefix="/historical-extractions", tags=["Historical extraction"]
)


async def get_run(
    backend: Backend, extraction_id: UUID
) -> tuple[ProvidesHistoricalExtractionStorage, HistoricalExtractionRun]:
    """Look up a run in a backend that supports historical extraction."""
    runs = backend.historical_extractions
    if runs is None:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Historical extraction requires PostgreSQL or TimescaleDB",
        )

    run = await runs.get_run(extraction_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No historical extraction with ID {extraction_id}",
        )
    return runs, run


@historical_extractions_router.get(
    "/{extraction_id}", summary="Get a historical extraction run"
)
@requires("lcs:review")
async def get_historical_extraction(
    request: Request, backend: DatabaseBackend, extraction_id: UUID
) -> HistoricalExtractionRun:
    """Return the run status and any error reported by the worker."""
    _, run = await get_run(backend, extraction_id)
    return run


@historical_extractions_router.post(
    "/{extraction_id}/retry",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry a failed historical extraction run",
)
@requires("lcs:review")
async def retry_historical_extraction(
    request: Request, backend: DatabaseBackend, extraction_id: UUID
) -> HistoricalExtractionRun:
    """Requeue a failed run for the worker using the same extraction ID."""
    runs, run = await get_run(backend, extraction_id)
    if run.status != "failed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only failed historical extractions can be retried",
        )

    queued = await runs.update_status(run, "queued")
    if queued is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Historical extraction changed before it could be requeued",
        )
    return queued

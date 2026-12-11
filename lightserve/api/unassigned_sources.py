"""
API for getting unassigned source information.
"""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Query, Request, status
from lightcurvedb.models.exceptions import (
    CandidateReviewConflictError,
    HistoricalExtractionUnavailableError,
    SourceNotFoundException,
)
from lightcurvedb.models.review import (
    CandidateDecisionCommand,
    CandidateMerge,
    CandidateMergeCommand,
    CandidateReviewDecision,
)
from lightcurvedb.models.source import ReviewStatus, Source
from lightcurvedb.models.unassigned_flux import UnassignedFluxMeasurement
from pydantic import Field

from lightserve.database import DatabaseBackend

from .auth import requires

unassigned_sources_router = APIRouter(prefix="/unassigned", tags=["Unassigned sources"])


class CandidateMergeRequest(CandidateMergeCommand):
    reviewer: str = Field(default="", exclude=True, deprecated=True)


class CandidateDecisionRequest(CandidateDecisionCommand):
    reviewer: str = Field(default="", exclude=True, deprecated=True)


def review_username(request: Request) -> str:
    """Return the verified SOAuth username used for audit attribution."""
    username = (request.user.display_name or "").strip()
    if not username or len(username) > 256:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="A valid SOAuth username is required to review candidates",
        )

    return username


@unassigned_sources_router.get(
    "/",
    summary="List unassigned sources",
    description="Return all sources with a candidate review. Requires scope lcs:review.",
)
@requires("lcs:review")
async def unassigned_sources_get_list(
    request: Request, backend: DatabaseBackend
) -> list[Source]:
    """
    Get all sources with a candidate review.
    """

    return await backend.unassigned_sources.get_all()


@unassigned_sources_router.get(
    "/search",
    summary="Get unassigned sources within an ICRS great-circle cone search",
    description=(
        "Search source positions within an ICRS cone. For sources without a fixed "
        "position, search their detections. Requires scope lcs:review."
    ),
)
@requires("lcs:review")
async def unassigned_sources_get_in_radius(
    request: Request,
    backend: DatabaseBackend,
    ra: float,
    dec: float,
    radius_arcmin: float = 2,
    review_status: ReviewStatus | None = Query(default=None, alias="status"),
) -> list[Source]:
    """
    Get unassigned sources within a cone search.
    """

    try:
        return await backend.unassigned_sources.get_in_radius(
            ra=ra, dec=dec, radius_arcmin=radius_arcmin, status=review_status
        )
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid parameters for cone search",
        )


@unassigned_sources_router.get(
    "/{source_id}",
    response_model_exclude_unset=True,
    summary="Get unassigned source by id",
    description="Return a source with its candidate review by identifier. Requires scope lcs:review.",
)
@requires("lcs:review")
async def unassigned_sources_get_by_id(
    request: Request,
    backend: DatabaseBackend,
    source_id: UUID = Path(..., description="Unassigned source identifier."),
) -> Source:
    """
    Get an unassigned source corresponding to a specific ID.
    """

    try:
        return await backend.unassigned_sources.get(source_id=source_id)
    except SourceNotFoundException:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No unassigned source with ID {source_id}",
        )


@unassigned_sources_router.get(
    "/flux/{source_id}",
    summary="Get a candidate's flux measurement history",
    description=(
        "Return detections pending review (assignment 1), assigned by review (2), "
        "or categorized as noise (3). Requires scope lcs:review."
    ),
)
@requires("lcs:review")
async def unassigned_flux_get_for_source(
    request: Request,
    backend: DatabaseBackend,
    source_id: UUID = Path(..., description="Unassigned source identifier."),
) -> list[UnassignedFluxMeasurement]:
    """
    Get flux for an unassigned source corresponding to a specific ID.
    """

    try:
        return await backend.unassigned_fluxes.get_for_source(source_id=source_id)
    except SourceNotFoundException:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No flux data for unassigned source with ID {source_id}",
        )


def _conflict(error: CandidateReviewConflictError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(error))


@unassigned_sources_router.post(
    "/merge",
    summary="Merge an unassigned source into another",
    description=(
        "Move the candidate's pending flux measurements and cutouts to the target "
        "candidate's source ID and mark the original candidate merged. Both candidates "
        "must be unmatched. Records the authenticated SOAuth username as reviewer. "
        "Requires scope lcs:review."
    ),
)
@requires("lcs:review")
async def unassigned_source_merge(
    request: Request,
    payload: CandidateMergeRequest,
    backend: DatabaseBackend,
) -> CandidateMerge:
    """
    Merge the candidate's observations into the specified target candidate.
    """
    command = CandidateMergeCommand(
        **payload.model_dump(), reviewer=review_username(request)
    )

    try:
        return await backend.unassigned_sources.merge(command)
    except CandidateReviewConflictError as error:
        raise _conflict(error)


@unassigned_sources_router.post(
    "/decision",
    summary="Record a review decision for an unassigned source",
    description=(
        "Record a terminal decision for an unmatched candidate. The 'external_match' "
        "and 'novel' outcomes assign pending flux measurements and cutouts to the "
        "existing catalog source under its original UUID. The 'noise' outcome "
        "marks the pending measurements and cutouts as noise in review history. "
        "Set queue_historical_extraction on a 'novel' decision to queue historical "
        "forced photometry and receive a historical_extraction_id. "
        "Records the authenticated SOAuth username as reviewer. "
        "Requires scope lcs:review."
    ),
)
@requires("lcs:review")
async def unassigned_source_decide(
    request: Request,
    payload: CandidateDecisionRequest,
    backend: DatabaseBackend,
) -> CandidateReviewDecision:
    """
    Record a terminal decision (noise, external_match, or novel) for an
    unassigned source.
    """
    command = CandidateDecisionCommand(
        **payload.model_dump(), reviewer=review_username(request)
    )

    try:
        return await backend.unassigned_sources.decide(command)
    except CandidateReviewConflictError as error:
        raise _conflict(error)
    except HistoricalExtractionUnavailableError as error:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(error)
        ) from error

"""
Add observations to a source.
"""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, UploadFile, status
from lightcurvedb.models.cutout import Cutout
from lightcurvedb.models.flux import FluxMeasurement

from lightgest.database import DatabaseBackend
from lightserve.database.catalog import catalog_errors

from .auth import requires

observations_router = APIRouter(prefix="/observations", tags=["Observations"])


@observations_router.put(
    "/",
    summary="Create observation",
    description=(
        "Create a flux measurement and optional cutout. Requires scope lcs:create."
    ),
)
@requires("lcs:create")
async def add_observation(
    request: Request,
    flux_measurement: FluxMeasurement,
    backend: DatabaseBackend,
    cutout: Cutout | None = None,
) -> tuple[UUID, UUID | None]:
    measurement_id = await backend.fluxes.create(measurement=flux_measurement)

    if cutout is not None:
        enforced_cutout = Cutout(
            **{**cutout.model_dump(), "measurement_id": measurement_id}
        )

        cutout_id = await backend.cutouts.create(cutout=enforced_cutout)
    else:
        cutout_id = None

    return measurement_id, cutout_id


@observations_router.put(
    "/batch",
    summary="Create observations in batch",
    description=(
        "Create multiple flux measurements with optional cutouts in a single call. "
        "Requires scope lcs:create."
    ),
)
@requires("lcs:create")
async def add_observation_batch(
    request: Request,
    backend: DatabaseBackend,
    flux_measurements: list[FluxMeasurement] | None = None,
    cutouts: list[Cutout] | None = None,
    resume: bool = False,
) -> None:
    """When resuming, keep observations already stored under their measurement IDs."""
    with catalog_errors():
        if flux_measurements:
            await backend.fluxes.create_batch(flux_measurements, resume=resume)

        if cutouts:
            await backend.cutouts.create_batch(cutouts, resume=resume)

    return


@observations_router.post(
    "/parquet",
    summary="Create flux measurements from Parquet",
    description=(
        "Upload a Parquet file of flux measurements. Requires scope lcs:create."
    ),
)
@requires("lcs:create")
async def add_observation_parquet(
    request: Request,
    file: UploadFile,
    backend: DatabaseBackend,
) -> None:
    try:
        await backend.fluxes.ingest_dataframe(parquet_bytes=file.file)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Error processing parquet file: {str(e)}",
        )

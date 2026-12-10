"""Snapshot downloads and sky and time queries over the shared source catalog."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal
from uuid import UUID

from astropy import units as u
from astropy.coordinates import ICRS
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from lightcurvedb.models.source import Source
from lightcurvedb.models.source_catalog import (
    AstroqueryService,
    EphemerisRecord,
    SolarSystemObject,
)
from pydantic import AwareDatetime
from socat.astroquery import AstroqueryReturn, cone_search
from starlette.types import Receive, Scope, Send

from lightserve.database import DatabaseBackend
from lightserve.database.catalog import catalog_errors

from .auth import requires

catalog_router = APIRouter(tags=["Source catalog"])
SQLITE_MEDIA_TYPE = "application/vnd.sqlite3"
RightAscension = Annotated[
    float, Query(ge=0, lt=360, description="ICRS right ascension in degrees.")
]
Declination = Annotated[
    float, Query(ge=-90, le=90, description="ICRS declination in degrees.")
]


class CatalogDownload(FileResponse):
    """Keep the temporary catalog until the response finishes sending."""

    def __init__(self, path: Path, directory: TemporaryDirectory):
        super().__init__(
            path,
            filename=path.name,
            media_type=SQLITE_MEDIA_TYPE,
            headers={"Cache-Control": "no-store"},
        )
        self.directory = directory

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.directory.cleanup()


@catalog_router.get(
    "/socat.sqlite",
    response_class=FileResponse,
    responses={
        200: {
            "content": {
                SQLITE_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}}
            }
        },
        409: {"description": "The source catalog changed or requires recovery."},
    },
)
@requires("lcs:read")
async def download_socat(request: Request, backend: DatabaseBackend) -> FileResponse:
    """Download a SQLite snapshot of the shared source catalog."""
    directory = TemporaryDirectory()
    path = Path(directory.name) / "socat.sqlite"
    try:
        with catalog_errors():
            await backend.sources.export_sqlite(path)
        return CatalogDownload(path, directory)
    except BaseException:
        directory.cleanup()
        raise


@catalog_router.get("/sources/box", response_model_exclude_unset=True)
@requires("lcs:read")
async def fixed_sources_in_box(
    request: Request,
    backend: DatabaseBackend,
    ra_min: RightAscension,
    ra_max: RightAscension,
    dec_min: Declination,
    dec_max: Declination,
) -> list[Source]:
    """Return stationary sources inside the inclusive ICRS box. RA bounds may cross zero."""
    if dec_min > dec_max:
        raise HTTPException(422, "Minimum declination exceeds maximum declination")
    return await backend.sources.fixed_sources(
        bounds=(ra_min, ra_max, dec_min, dec_max)
    )


@catalog_router.get("/sources/flagged/{flag}", response_model_exclude_unset=True)
@requires("lcs:read")
async def flagged_sources(
    request: Request,
    backend: DatabaseBackend,
    flag: Literal["monitored", "pointing"],
    t_min: AwareDatetime,
    t_max: AwareDatetime,
) -> list[Source | SolarSystemObject]:
    """Find flagged fixed sources and moving objects with ephemerides in the inclusive UTC window."""
    catalog = backend.sources
    with catalog_errors():
        moving = await catalog.moving_objects(t_min, t_max, flag=flag)
        fixed = await catalog.fixed_sources(flag=flag)
    return [*fixed, *moving]


@catalog_router.get("/solar-system-objects/")
@requires("lcs:read")
async def solar_system_objects(
    request: Request,
    backend: DatabaseBackend,
    name: str | None = None,
    mpc_id: int | None = None,
) -> list[SolarSystemObject]:
    """List solar system objects, or look up one by its name or Minor Planet Center number."""
    records = await backend.sources.find_ssos(name=name, mpc_id=mpc_id)
    if (name is not None or mpc_id is not None) and not records:
        raise HTTPException(404, "No matching solar system object")
    return records


@catalog_router.get("/solar-system-objects/box")
@requires("lcs:read")
async def moving_objects_in_box(
    request: Request,
    backend: DatabaseBackend,
    ra_min: RightAscension,
    ra_max: RightAscension,
    dec_min: Declination,
    dec_max: Declination,
    t_min: AwareDatetime,
    t_max: AwareDatetime,
) -> list[SolarSystemObject]:
    """Find each object with an ephemeris point inside the inclusive ICRS box and UTC window."""
    if dec_min > dec_max:
        raise HTTPException(422, "Minimum declination exceeds maximum declination")
    with catalog_errors():
        return await backend.sources.moving_objects(
            t_min,
            t_max,
            bounds=(ra_min, ra_max, dec_min, dec_max),
        )


@catalog_router.get("/solar-system-objects/{sso_id}")
@requires("lcs:read")
async def solar_system_object(
    request: Request, backend: DatabaseBackend, sso_id: UUID
) -> SolarSystemObject:
    """Get the time-independent identity and observing flags of one solar system object."""
    rows = await backend.sources.find_ssos(sso_id=sso_id)
    if not rows:
        raise HTTPException(404, "No matching solar system object")
    return rows[0]


@catalog_router.get("/solar-system-objects/{sso_id}/ephemerides")
@requires("lcs:read")
async def object_ephemerides(
    request: Request,
    backend: DatabaseBackend,
    sso_id: UUID,
    t_min: AwareDatetime | None = None,
    t_max: AwareDatetime | None = None,
) -> list[EphemerisRecord]:
    """List positions in time order. Supply both timezone-aware bounds for an inclusive window."""
    with catalog_errors():
        return await backend.sources.points(sso_id=sso_id, start=t_min, end=t_max)


@catalog_router.get("/ephemerides/{ephem_id}")
@requires("lcs:read")
async def ephemeris(
    request: Request, backend: DatabaseBackend, ephem_id: UUID
) -> EphemerisRecord:
    """Get a single ICRS position, UTC time and optional reference flux density in mJy."""
    with catalog_errors():
        (point,) = await backend.sources.points(ephem_id=ephem_id)
    return point


@catalog_router.get("/astroquery-services/")
@requires("lcs:read")
async def astroquery_services(
    request: Request,
    backend: DatabaseBackend,
    name: str | None = None,
) -> list[AstroqueryService]:
    """List registered Astroquery services, optionally selecting an exact service name."""
    services = await backend.sources.find_services(name=name)
    if name is not None and not services:
        raise HTTPException(404, "No matching Astroquery service")
    return services


@catalog_router.get("/astroquery-services/cone")
@requires("lcs:read")
async def astroquery_cone(
    request: Request,
    backend: DatabaseBackend,
    ra: RightAscension,
    dec: Declination,
    radius: Annotated[
        float, Query(ge=0, description="Angular search radius in arcminutes.")
    ],
) -> list[AstroqueryReturn]:
    """Search the registered remote catalogs around an ICRS position. Flux density is in mJy."""
    services = await backend.sources.find_services()
    return await cone_search(
        ICRS(ra=ra * u.deg, dec=dec * u.deg), services, radius * u.arcmin
    )


@catalog_router.get("/astroquery-services/{service_id}")
@requires("lcs:read")
async def astroquery_service(
    request: Request, backend: DatabaseBackend, service_id: UUID
) -> AstroqueryService:
    """Get one registered service and its remote column configuration."""
    services = await backend.sources.find_services(service_id=service_id)
    if not services:
        raise HTTPException(404, "No matching Astroquery service")
    return services[0]

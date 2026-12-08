"""Register and update astronomical catalog records in the LightGest application."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from lightcurvedb.models.source import Source, SourceMetadata, SourceProperties
from lightcurvedb.models.source_catalog import (
    AstroqueryService,
    EphemerisPoint,
    EphemerisRecord,
    SolarSystemObject,
)
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from socat.astroquery import get_source_info

from lightgest.database import DatabaseBackend
from lightserve.database.catalog import catalog_errors

from .auth import requires

catalog_router = APIRouter(tags=["Source catalog"])


class SourceChanges(BaseModel):
    """Fields to update on a fixed source. ICRS coordinates are in degrees and flux density in mJy."""

    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    # Only explicitly supplied fields are written. A supplied coordinate must be numeric.
    ra: float = Field(default_factory=float)
    dec: float = Field(default_factory=float, ge=-90, le=90)
    flux_mjy: float | None = None
    monitored: bool | None = None
    pointing: bool | None = None
    variable: bool | None = None
    extra: SourceMetadata | None = None
    properties: SourceProperties | None = None


class SolarSystemChanges(BaseModel):
    """Time-independent attributes and observing flags of a solar system object."""

    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    mpc_id: int | None = None
    monitored: bool | None = None
    pointing: bool | None = None


class ServiceChanges(BaseModel):
    """Registered service name and JSON options describing its remote catalog columns."""

    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    config: dict[str, Any] | None = None


class EphemerisInput(EphemerisPoint):
    """One ICRS ephemeris point and optional cross-checks for the parent object's identity."""

    name: str | None = None
    mpc_id: int | None = None


class EphemerisChanges(BaseModel):
    """Fields to update at one UTC instant. Name and MPC number cross-check the parent object."""

    model_config = ConfigDict(extra="forbid")
    sso_id: UUID | None = None
    time: AwareDatetime | None = None
    ra_deg: float | None = Field(default=None, ge=0, lt=360)
    dec_deg: float | None = Field(default=None, ge=-90, le=90)
    flux_mjy: float | None = None
    name: str | None = None
    mpc_id: int | None = None


@catalog_router.patch("/sources/{source_id}", response_model_exclude_unset=True)
@requires("lcs:create")
async def update_source(
    request: Request, backend: DatabaseBackend, source_id: UUID, content: SourceChanges
) -> Source:
    """Update the supplied attributes of a stationary source in the shared catalog."""
    with catalog_errors():
        return await backend.sources.update_fixed(
            source_id,
            content.model_dump(exclude_unset=True),
        )


@catalog_router.post("/sources/resolve", response_model_exclude_unset=True)
@requires("lcs:create")
async def resolve_source(
    request: Request, backend: DatabaseBackend, name: str, astroquery_service: str
) -> Source:
    """Resolve an object name through a registered Astroquery service and store its ICRS position and flux."""
    services = await backend.sources.find_services(name=astroquery_service)
    if not services:
        raise HTTPException(404, "No matching Astroquery service")
    with catalog_errors():
        info = await get_source_info(
            name,
            astroquery_service,
            requested_params=["ra", "dec", "flux"],
            config=services[0].config,
        )
        if info["ra"] is None or info["dec"] is None:
            raise HTTPException(
                422, f"No position found for {name} in {astroquery_service}"
            )
        source = Source(
            name=name, ra=info["ra"], dec=info["dec"], flux_mjy=info["flux"]
        )
        await backend.sources.create(source)
        return source


@catalog_router.put("/solar-system-objects/")
@requires("lcs:create")
async def create_sso(
    request: Request, backend: DatabaseBackend, content: SolarSystemObject
) -> SolarSystemObject:
    """Register a moving object's persistent SO identifier, name, MPC number and observing flags."""
    with catalog_errors():
        return await backend.sources.create_sso(content)


@catalog_router.patch("/solar-system-objects/{sso_id}")
@requires("lcs:create")
async def update_sso(
    request: Request,
    backend: DatabaseBackend,
    sso_id: UUID,
    content: SolarSystemChanges,
) -> SolarSystemObject:
    """Update the supplied identity or observing fields on a solar system object."""
    with catalog_errors():
        return await backend.sources.update_sso(
            sso_id,
            content.model_dump(exclude_unset=True),
        )


@catalog_router.delete("/solar-system-objects/{sso_id}")
@requires("lcs:delete")
async def delete_sso(request: Request, backend: DatabaseBackend, sso_id: UUID) -> None:
    """Delete a solar system object and its ephemerides while preserving its photometry identity."""
    with catalog_errors():
        await backend.sources.delete_sso(sso_id)


@catalog_router.put("/ephemerides/")
@requires("lcs:create")
async def create_ephemeris(
    request: Request, backend: DatabaseBackend, content: EphemerisInput
) -> EphemerisRecord:
    """Register one UTC ephemeris point, checking any supplied name and MPC number against its parent."""
    with catalog_errors():
        return await backend.sources.save_ephemeris(
            content.model_dump(exclude={"name", "mpc_id"}),
            name=content.name,
            mpc_id=content.mpc_id,
        )


@catalog_router.patch("/ephemerides/{ephem_id}")
@requires("lcs:create")
async def update_ephemeris(
    request: Request,
    backend: DatabaseBackend,
    ephem_id: UUID,
    content: EphemerisChanges,
) -> EphemerisRecord:
    """Update a point's ICRS position, time, flux or parent and validate any supplied parent identifiers."""
    fields = content.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(422, "Supply at least one ephemeris field")
    name, mpc_id = fields.pop("name", None), fields.pop("mpc_id", None)
    with catalog_errors():
        return await backend.sources.save_ephemeris(
            fields,
            existing_id=ephem_id,
            name=name,
            mpc_id=mpc_id,
        )


@catalog_router.delete("/ephemerides/{ephem_id}")
@requires("lcs:delete")
async def delete_ephemeris(
    request: Request, backend: DatabaseBackend, ephem_id: UUID
) -> None:
    """Delete one ephemeris point by its SO identifier."""
    with catalog_errors():
        await backend.sources.delete_ephemeris(ephem_id)


@catalog_router.put("/astroquery-services/")
@requires("lcs:create")
async def create_service(
    request: Request, backend: DatabaseBackend, content: AstroqueryService
) -> AstroqueryService:
    """Register an Astroquery service together with its remote column configuration."""
    with catalog_errors():
        return await backend.sources.create_service(content)


@catalog_router.patch("/astroquery-services/{service_id}")
@requires("lcs:create")
async def update_service(
    request: Request,
    backend: DatabaseBackend,
    service_id: UUID,
    content: ServiceChanges,
) -> AstroqueryService:
    """Update the registered name or JSON configuration of an Astroquery service."""
    with catalog_errors():
        return await backend.sources.update_service(
            service_id,
            content.model_dump(exclude_unset=True),
        )


@catalog_router.delete("/astroquery-services/{service_id}")
@requires("lcs:delete")
async def delete_service(
    request: Request, backend: DatabaseBackend, service_id: UUID
) -> None:
    """Delete a registered Astroquery service by its SO identifier."""
    with catalog_errors():
        await backend.sources.delete_service(service_id)

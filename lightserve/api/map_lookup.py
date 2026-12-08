"""Look up depth-one maps and their contributing observations."""

from typing import Annotated
from uuid import UUID

from astropy import units as u
from astropy.coordinates import ICRS
from fastapi import APIRouter, Query, Request
from lightcurvedb.models.mapcat import DepthOneMap, TODDepthOne

from lightserve.database import DatabaseBackend
from lightserve.database.catalog import catalog_errors

from .auth import requires

map_lookup_router = APIRouter(prefix="/maps", tags=["Maps"])


@map_lookup_router.get("/at-position")
@requires("lcs:read")
async def maps_at_position(
    request: Request,
    backend: DatabaseBackend,
    ra: Annotated[
        float, Query(ge=-180, le=360, description="ICRS right ascension in degrees.")
    ],
    dec: Annotated[
        float, Query(ge=-90, le=90, description="ICRS declination in degrees.")
    ],
) -> list[DepthOneMap]:
    """List depth-one maps with registered coverage in the position's ten-degree tile."""
    return await backend.maps.maps_by_coverage(ICRS(ra=ra * u.deg, dec=dec * u.deg))


@map_lookup_router.get("/by-observation")
@requires("lcs:read")
async def maps_by_observation(
    request: Request,
    backend: DatabaseBackend,
    obs_id: Annotated[
        list[str],
        Query(description="SO observation ID. Repeat to look up several observations."),
    ],
) -> dict[str, list[DepthOneMap]]:
    """Return the maps for each observation, including an empty list for a registered TOD without maps."""
    with catalog_errors():
        maps, _ = await backend.maps.maps_by_observations(obs_id)
    return {identifier: maps.get(identifier, []) for identifier in obs_id}


@map_lookup_router.get("/{map_id:uuid}/observations")
@requires("lcs:read")
async def observations_for_map(
    request: Request, backend: DatabaseBackend, map_id: UUID
) -> list[TODDepthOne]:
    """List the time-ordered data records used to make one depth-one map."""
    with catalog_errors():
        return await backend.maps.observations_for_map(map_id)

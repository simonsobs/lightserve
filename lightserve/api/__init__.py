"""
Main API App for lightserve.
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from lightserve.database import lifespan

from .auth import setup_auth
from .catalog import catalog_router
from .cutouts import cutouts_router
from .historical_extractions import historical_extractions_router
from .lightcurves import lightcurves_router
from .map_lookup import map_lookup_router
from .maps import maps_router
from .settings import settings
from .sources import sources_router
from .unassigned_sources import unassigned_sources_router

openapi_tags = [
    {
        "name": "Maps",
        "description": "Map catalog records, product relationships and sky coverage. Requires lcs:read.",
    },
    {
        "name": "Source catalog",
        "description": "Fixed-source, ephemeris and remote catalog queries. Requires lcs:read.",
    },
    {
        "name": "Lightcurves",
        "description": (
            "Read-only lightcurve retrieval backed by lightcurvedb. "
            "Entities: Source, FluxMeasurement, Instrument/Frequency views. "
            "Requires scope lcs:read."
        ),
    },
    {
        "name": "Sources",
        "description": (
            "Read-only source catalog and statistics backed by lightcurvedb. "
            "Entities: Source, SourceStatistics. Requires scope lcs:read."
        ),
    },
    {
        "name": "Cutouts",
        "description": (
            "Retrieve cutouts for flux measurements backed by lightcurvedb. "
            "Entities: Cutout, FluxMeasurement. Requires scope lcs:read."
        ),
    },
    {
        "name": "Historical extraction",
        "description": "Check and retry historical forced photometry runs. Requires scope lcs:review.",
    },
]

app = FastAPI(openapi_tags=openapi_tags, lifespan=lifespan)

if settings.add_cors:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

app = setup_auth(app)

app.include_router(lightcurves_router)
app.include_router(map_lookup_router)
app.include_router(maps_router)
app.include_router(catalog_router)
app.include_router(sources_router)
app.include_router(cutouts_router)
app.include_router(unassigned_sources_router)
app.include_router(historical_extractions_router)

if settings.telemetry.enable:
    from lightserve.telemetry import configure_telemetry

    configure_telemetry(app, settings.telemetry)

"""
Main API App for lightgest.
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from lightgest.database import lifespan

from .auth import setup_auth
from .catalog import catalog_router
from .instruments import instrument_router
from .maps import maps_router
from .observations import observations_router
from .settings import settings
from .sources import sources_router

openapi_tags = [
    {
        "name": "Maps",
        "description": "Register and replace map catalog records with lcs:create or remove them with lcs:delete.",
    },
    {
        "name": "Source catalog",
        "description": "Register and update catalog entries with lcs:create or remove them with lcs:delete.",
    },
    {
        "name": "Sources",
        "description": (
            "Create and delete sources in lightcurvedb. "
            "Entity: Source. Requires scopes lcs:create or lcs:delete."
        ),
    },
    {
        "name": "Observations",
        "description": (
            "Ingest flux measurements and optional cutouts into lightcurvedb. "
            "Entities: FluxMeasurement, Cutout. Requires scope lcs:create."
        ),
    },
    {
        "name": "Instruments",
        "description": (
            "Create and delete instruments in lightcurvedb. "
            "Entity: Instrument. Requires scopes lcs:create or lcs:delete."
        ),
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

app.include_router(sources_router)
app.include_router(maps_router)
app.include_router(catalog_router)
app.include_router(observations_router)
app.include_router(instrument_router)

if settings.telemetry.enable:
    from lightserve.telemetry import configure_telemetry

    configure_telemetry(app, settings.telemetry)

"""Read map products, observations, processing results and their catalog links."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from lightcurvedb.models.mapcat import MapRecord
from pydantic import BaseModel, ConfigDict, create_model

from lightserve.database import DatabaseBackend
from lightserve.database.catalog import catalog_errors
from lightserve.database.maps import MAP_COLLECTIONS, map_item

from .auth import requires

maps_router = APIRouter(prefix="/maps", tags=["Maps"])


def register_map_reads(model: type[MapRecord], collection: str) -> None:
    """
    Register collection and item GET routes on the map router.

    Each entry in ``MAP_COLLECTIONS`` gets its own pair of handlers so FastAPI
    can validate requests and describe responses using that record's schema.
    The collection route accepts optional equality filters on scalar fields.
    The item route requires the full primary key. For keys containing a string,
    all key fields are query parameters on the collection's ``/record`` route.
    Other keys are passed as path parameters.

    Parameters
    ----------
    model : type[MapRecord]
        Record class for this catalog relation.
    collection : str
        Path relative to ``/maps``, such as ``/coadds``. An empty string
        registers the depth-one map collection at ``/maps/``.
    """

    item_path, key_model = map_item(model, collection)

    scalar_types = {t | None for t in (str, int, float, bool, datetime, UUID)}
    filters_model = create_model(
        f"{model.__name__}Filters",
        __config__=ConfigDict(extra="forbid"),
        **{
            name: (field.rebuild_annotation() | None, None)
            for name, field in model.model_fields.items()
            if field.annotation | None in scalar_types
        },
    )

    @maps_router.get(
        collection + "/", name=f"List {model.__name__}", response_model=list[model]
    )
    @requires("lcs:read")
    async def list_records(
        request: Request,
        backend: DatabaseBackend,
        filters: Annotated[filters_model, Query()],
    ) -> list[MapRecord]:
        """Return matching catalog records. Each supplied filter requires equality."""

        with catalog_errors():
            return await backend.maps.find(
                model, **filters.model_dump(exclude_none=True)
            )

    @maps_router.get(item_path, name=f"Get {model.__name__}", response_model=model)
    @requires("lcs:read")
    async def get_record(
        request: Request, backend: DatabaseBackend, key: BaseModel = Depends(key_model)
    ) -> MapRecord:
        """Return the record identified by the supplied primary key."""

        with catalog_errors():
            return await backend.maps.get(model, **key.model_dump())


for model, collection in MAP_COLLECTIONS.items():
    register_map_reads(model, collection)

"""Register, replace and delete map catalog records."""

from fastapi import APIRouter, Depends, HTTPException, Request
from lightcurvedb.models.mapcat import MapRecord
from pydantic import BaseModel

from lightgest.database import DatabaseBackend
from lightserve.database.catalog import catalog_errors
from lightserve.database.maps import MAP_COLLECTIONS, map_item

from .auth import requires

maps_router = APIRouter(prefix="/maps", tags=["Maps"])


def register_map_writes(model: type[MapRecord], collection: str) -> None:
    """Expose typed write routes for a single map catalog relation."""
    item_path, key_model = map_item(model, collection)

    @maps_router.put(
        collection + "/", name=f"Create {model.__name__}", response_model=model
    )
    @requires("lcs:create")
    async def create_record(
        request: Request, backend: DatabaseBackend, content: model
    ) -> MapRecord:
        """Register a catalog record and return it with its assigned identifiers."""
        with catalog_errors():
            return await backend.maps.create(content)

    @maps_router.put(item_path, name=f"Replace {model.__name__}", response_model=model)
    @requires("lcs:create")
    async def replace_record(
        request: Request,
        backend: DatabaseBackend,
        content: model,
        key: BaseModel = Depends(key_model),
    ) -> MapRecord:
        """Replace the full record at this key. Explicit body identifiers must match the URL."""
        identity = key.model_dump()
        for name, value in identity.items():
            if name in content.model_fields_set and getattr(content, name) != value:
                raise HTTPException(422, f"{name} must match the URL")
        with catalog_errors():
            return await backend.maps.update(content.model_copy(update=identity))

    @maps_router.delete(item_path, name=f"Delete {model.__name__}", status_code=204)
    @requires("lcs:delete")
    async def delete_record(
        request: Request, backend: DatabaseBackend, key: BaseModel = Depends(key_model)
    ) -> None:
        """Remove the record identified by the supplied primary key."""
        with catalog_errors():
            await backend.maps.delete(model, **key.model_dump())


for model, collection in MAP_COLLECTIONS.items():
    register_map_writes(model, collection)

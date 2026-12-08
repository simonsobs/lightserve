"""Map catalog routes shared by LightServe and LightGest.

``MAP_COLLECTIONS`` maps each record class to its collection under ``/maps``.
The empty path places depth-one maps at the root of that router.
"""

from lightcurvedb.models import mapcat
from pydantic import BaseModel, create_model

MAP_COLLECTIONS: dict[type[mapcat.MapRecord], str] = {
    mapcat.DepthOneCoadd: "/coadds",
    mapcat.TODDepthOne: "/observations",
    mapcat.AtomicMap: "/atomic",
    mapcat.AtomicMapCoadd: "/atomic-coadds",
    mapcat.PlanetMap: "/planet",
    mapcat.PlanetMapFit: "/planet-fits",
    mapcat.PlanetTodFit: "/planet-tod-fits",
    mapcat.TimeDomainProcessing: "/processing-status",
    mapcat.PointingResidual: "/pointing-residuals",
    mapcat.PipelineInformation: "/pipeline-information",
    mapcat.SkyCoverage: "/sky-coverage",
    mapcat.DepthOneToCoadd: "/links/map-coadd",
    mapcat.TODToMap: "/links/observation-map",
    mapcat.AtomicMapToCoadd: "/links/atomic-coadd",
    mapcat.CoaddMapToCoadd: "/links/coadd-coadd",
    mapcat.DepthOneMap: "",
}


def map_item(
    model: type[mapcat.MapRecord], collection: str
) -> tuple[str, type[BaseModel]]:
    """
    Build the item route and its primary-key model for a map collection.

    If any key field is a string, the route takes the entire key as query
    parameters at ``/record`` under the collection. Otherwise, the key fields
    form path segments in database key order. The depth-one map route uses a
    UUID path converter so it can share the router root with named collections.

    Parameters
    ----------
    model : type[MapRecord]
        Catalog record class whose primary key is declared in ``MAP_TABLES``.
    collection : str
        Collection path for that model from ``MAP_COLLECTIONS``.

    Returns
    -------
    path : str
        FastAPI item path relative to the ``/maps`` prefix.
    key_model : type[BaseModel]
        Pydantic model requiring every primary-key field, including integer IDs
        assigned by storage when a record is created.
    """

    _, keys = mapcat.MAP_TABLES[model]
    fields = {}

    for name in keys:
        field = model.model_fields[name]
        annotation = field.rebuild_annotation()
        # Generated integer IDs are optional on insert and required in an item URL.
        if field.annotation == int | None:
            annotation = int
        fields[name] = (annotation, ...)

    key_model = create_model(f"{model.__name__}Key", **fields)

    if any(model.model_fields[name].annotation is str for name in keys):
        # Observing and detector names may contain slashes, dots or empty strings.
        path = collection + "/record"
    elif model is mapcat.DepthOneMap:
        # Allow requests such as /maps/coadds to redirect to their collection.
        path = "/{map_id:uuid}"
    else:
        path = collection + "".join("/{" + name + "}" for name in keys)

    return path, key_model

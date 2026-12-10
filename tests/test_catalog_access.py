"""Catalog routes share each application's database lifecycle and authorization."""

from pathlib import Path
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from lightcurvedb.config import settings
from lightcurvedb.models.source_catalog import SolarSystemObject
from soauth.toolkit.fastapi import mock_global_setup

from lightgest.api import app as ingest_app
from lightgest.api.catalog import catalog_router as write_router
from lightgest.api.maps import maps_router as map_write_router
from lightgest.database import get_backend as get_write_backend
from lightserve.api import app as read_app
from lightserve.api.catalog import catalog_router as read_router
from lightserve.api.maps import maps_router as map_read_router
from lightserve.database import get_backend as get_read_backend


def test_in_memory_catalog_uses_application_backend(monkeypatch):
    monkeypatch.setattr(settings, "backend_type", "sqlite")
    monkeypatch.setattr(settings, "sqlite_path", Path(":memory:"))
    with TestClient(ingest_app) as ingest:
        result = ingest.put(
            "/solar-system-objects/", json={"name": "Ceres", "mpc_id": 1}
        )
        result.raise_for_status()
        (stored,) = ingest.portal.call(ingest_app.database_backend.sources.find_ssos)
        assert stored.sso_id == UUID(result.json()["sso_id"])

    with TestClient(read_app) as read:
        source = SolarSystemObject(name="Vesta", mpc_id=4)
        read.portal.call(
            read_app.database_backend.sources.create_sso,
            source,
        )
        result = read.get(f"/solar-system-objects/{source.sso_id}")
        result.raise_for_status()
        assert result.json()["mpc_id"] == 4


@pytest.mark.parametrize(
    ("router", "dependency", "grants", "method", "path", "body"),
    [
        (map_read_router, get_read_backend, [], "GET", "/maps/", None),
        (read_router, get_read_backend, ["lcs:review"], "GET", "/socat.sqlite", None),
        (
            map_write_router,
            get_write_backend,
            ["lcs:delete"],
            "PUT",
            "/maps/sky-coverage/",
            {"map_id": "00000000-0000-0000-0000-000000000001", "x": 2, "y": 4},
        ),
        (
            map_write_router,
            get_write_backend,
            ["lcs:create"],
            "DELETE",
            "/maps/00000000-0000-0000-0000-000000000001",
            None,
        ),
        (
            read_router,
            get_read_backend,
            ["lcs:create"],
            "GET",
            "/solar-system-objects/",
            None,
        ),
        (
            write_router,
            get_write_backend,
            ["lcs:read"],
            "PUT",
            "/solar-system-objects/",
            {"name": "Ceres"},
        ),
        (
            write_router,
            get_write_backend,
            ["lcs:create"],
            "DELETE",
            "/solar-system-objects/00000000-0000-0000-0000-000000000001",
            None,
        ),
    ],
)
def test_catalog_requires_service_grant(router, dependency, grants, method, path, body):
    app = mock_global_setup(FastAPI(), grants=grants)
    app.include_router(router)
    app.dependency_overrides[dependency] = lambda: None
    with TestClient(app) as client:
        assert client.request(method, path, json=body).status_code == 403

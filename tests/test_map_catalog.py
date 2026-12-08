"""Manage map records through the ingest service and look them up through the read service."""

import sqlite3
from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from lightcurvedb.config import settings
from lightcurvedb.models.mapcat import DepthOneMap, PlanetTodFit

from lightgest.api import app as ingest_app
from lightserve.api import app as read_app
from lightserve.database.catalog import catalog_errors


@pytest.fixture(params=["sqlite", "parquet"])
def services(request, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "backend_type", request.param)
    monkeypatch.setattr(settings, "sqlite_path", tmp_path / "catalog.sqlite")
    monkeypatch.setattr(settings, "parquet_base_path", tmp_path)
    with TestClient(ingest_app) as ingest, TestClient(read_app) as read:
        yield ingest, read


@pytest.mark.parametrize("error_type", [sqlite3.IntegrityError, psycopg.IntegrityError])
def test_sql_conflict_omits_database_details(error_type):
    diagnostic = "Failing row contains private catalog metadata"
    with pytest.raises(HTTPException) as exc, catalog_errors():
        raise error_type(diagnostic)
    assert exc.value.status_code == 409
    assert diagnostic not in exc.value.detail


def test_map_lifecycle(services):
    ingest, read = services
    timestamp = "2026-01-01T00:00:00Z"
    body = {
        "map_name": "nightly",
        "tube_slot": "i1",
        "frequency": "f090",
        "ctime": timestamp,
        "start_time": timestamp,
        "stop_time": timestamp,
        "notes": {"quality": "photometric"},
    }
    created = ingest.put("/maps/", json=body)
    created.raise_for_status()
    record = created.json()
    key = record["map_id"]
    path = f"/maps/{key}"
    stored = read.get(path).json()
    assert DepthOneMap.model_validate(stored) == DepthOneMap.model_validate(record)
    assert read.get("/maps/", params={"frequency": "f090"}).json() == [stored]
    assert read.get("/maps/", params={"frequency": "f150"}).json() == []
    assert read.get("/maps/", params={"misspelled_filter": "a"}).status_code == 422
    assert read.get("/maps/coadds", follow_redirects=False).status_code == 307
    assert ingest.put("/maps/", json=record).status_code == 409
    assert ingest.put(path, json=body | {"map_id": str(uuid4())}).status_code == 422
    changed = ingest.put(path, json=body | {"map_name": "reprocessed"})
    changed.raise_for_status()
    assert changed.json()["map_id"] == key
    assert read.get(path).json()["map_name"] == "reprocessed"

    tile = {"map_id": key, "x": 0, "y": 11}
    tile_path = f"/maps/sky-coverage/{key}/0/11"
    ingest.put("/maps/sky-coverage/", json=tile).raise_for_status()
    assert read.get(tile_path).json() == tile
    assert ingest.put(tile_path, json=tile).json() == tile
    assert read.get("/maps/sky-coverage/", params={"map_id": key}).json() == [tile]
    assert ingest.delete(path).status_code == 204
    assert read.get(tile_path).status_code == 404
    assert ingest.delete(path).status_code == 404
    assert ingest.put(path, json=body).status_code == 404
    assert ingest.put("/maps/sky-coverage/", json=tile).status_code == 409


def test_planet_detector_identity(services):
    ingest, read = services
    identity = {
        "obs_id": "season/obs-001",
        "telescope": "sat3",
        "freq_channel": "f090",
        "wafer": ".",
        "source": "",
    }
    timestamp = "2026-01-01T00:00:00Z"
    ingest.put("/maps/planet/", json=identity | {"ctime": timestamp}).raise_for_status()
    key = identity | {"detid": "det/17?Q&U"}
    fit = key | {"ctime": timestamp, "amplitude": 4.5}
    created = ingest.put("/maps/planet-tod-fits/", json=fit)
    created.raise_for_status()
    path = "/maps/planet-tod-fits/record"
    stored = PlanetTodFit.model_validate(read.get(path, params=key).json())
    assert stored == PlanetTodFit.model_validate(created.json())
    replaced = ingest.put(path, params=key, json=fit | {"amplitude": 2.5})
    assert replaced.json()["amplitude"] == 2.5
    assert read.get(path, params=identity).status_code == 422
    assert ingest.delete(path, params=key).status_code == 204
    assert read.get(path, params=key).status_code == 404


def test_planet_keys_in_openapi():
    common = {"obs_id", "telescope", "freq_channel", "wafer", "source"}
    for app in (read_app, ingest_app):
        paths = app.openapi()["paths"]
        for collection in ("planet", "planet-fits", "planet-tod-fits"):
            expected = common | {"detid"} if collection == "planet-tod-fits" else common
            for operation in paths[f"/maps/{collection}/record"].values():
                parameters = operation["parameters"]
                assert {p["name"] for p in parameters} == expected
                assert all(p["in"] == "query" and p["required"] for p in parameters)

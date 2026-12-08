"""Look up coverage and follow observation links through the public map API."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from lightcurvedb.config import settings

from lightgest.api import app as ingest_app
from lightserve.api import app as read_app


@pytest.mark.parametrize("engine", ["sqlite", "parquet"])
def test_map_extraction_by_position_and_observation(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "backend_type", engine)
    monkeypatch.setattr(settings, "sqlite_path", tmp_path / "maps.sqlite")
    monkeypatch.setattr(settings, "parquet_base_path", tmp_path)
    time = "2025-01-22T01:00:00Z"
    with TestClient(ingest_app) as ingest, TestClient(read_app) as read:

        def register(path, record):
            response = ingest.put(path, json=record)
            response.raise_for_status()
            return response.json()

        scan = register(
            "/maps/",
            dict(
                map_name="night scan",
                tube_slot="i1",
                frequency="f090",
                ctime=time,
                start_time=time,
                stop_time=time,
            ),
        )
        map_id = scan["map_id"]
        register("/maps/sky-coverage/", {"map_id": map_id, "x": 35, "y": 9})
        for ra in (-1, 359):
            assert read.get(
                "/maps/at-position", params={"ra": ra, "dec": 2}
            ).json() == [scan]
        assert read.get("/maps/at-position", params={"ra": 0, "dec": 2}).json() == []
        assert (
            read.get("/maps/at-position", params={"ra": 0, "dec": 91}).status_code
            == 422
        )

        fields = dict(telescope="LAT", tube_slot="i1", frequency="f090", ctime=time)
        tod = register("/maps/observations/", dict(obs_id="scan-1", **fields))
        register("/maps/observations/", dict(obs_id="scan-2", **fields))
        assert read.get(f"/maps/{map_id}/observations").json() == []
        register(
            "/maps/links/observation-map/", {"tod_id": tod["tod_id"], "map_id": map_id}
        )
        found = read.get(
            "/maps/by-observation", params={"obs_id": ["scan-2", "scan-1"]}
        )
        assert found.json() == {"scan-2": [], "scan-1": [scan]}
        assert read.get(f"/maps/{map_id}/observations").json() == [tod]
        assert (
            read.get("/maps/by-observation", params={"obs_id": "unknown"}).status_code
            == 404
        )
        assert read.get(f"/maps/{uuid4()}/observations").status_code == 404

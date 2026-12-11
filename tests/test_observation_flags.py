import csv
from io import BytesIO, StringIO
from uuid import UUID, uuid4

import h5py
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from lightcurvedb.config import settings
from lightcurvedb.models import PhotometryAssignment
from lightcurvedb.models.flux import FluxMeasurement
from soauth.toolkit.fastapi import mock_global_setup

from lightgest.api import app as ingest_app
from lightserve.api import app as read_app
from lightserve.api.cutouts import cutouts_router
from lightserve.database import get_backend


@pytest.fixture
def clients(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "backend_type", "parquet")
    monkeypatch.setattr(settings, "parquet_base_path", tmp_path)
    with TestClient(ingest_app) as ingest, TestClient(read_app) as read:
        yield ingest, read


@pytest.fixture
def measurement():
    return {
        "measurement_id": str(uuid4()),
        "source_id": str(uuid4()),
        "time": "2026-01-01T00:00:00Z",
        "frequency": 150,
        "module": "i1",
        "ra": 0,
        "dec": 0,
        "ra_uncertainty": None,
        "dec_uncertainty": None,
        "flux": 1,
        "flux_err": 0.1,
        "flags": (1 << 31) | 1,
        "flag_overrides": 1,
    }


def test_observation_masks_in_downloads(clients, measurement):
    ingest, read = clients
    measurement["assignment"] = 2
    cutout = {
        **{
            key: measurement[key]
            for key in ("source_id", "time", "frequency", "module", "assignment")
        },
        "units": "mJy",
        "data": [[1.0]],
        "flags": 12,
        "flag_overrides": 4,
    }
    response = ingest.put(
        "/observations/", json={"flux_measurement": measurement, "cutout": cutout}
    )
    assert response.status_code == 200, response.text
    measurement_id, cutout_id = response.json()
    source_id = measurement["source_id"]
    url = f"/lightcurves/{source_id}"
    expected = (measurement["flags"], measurement["flag_overrides"])

    history = read.get(f"/unassigned/flux/{source_id}")
    assert history.status_code == 200
    assert history.json()[0]["assignment"] == 2

    csv_download = read.get(f"{url}.csv")
    assert csv_download.status_code == 200
    row = next(csv.DictReader(StringIO(csv_download.text)))
    assert (int(row["flags"]), int(row["flag_overrides"])) == expected
    assert int(row["assignment"]) == 2

    parquet = read.get(f"{url}.parquet")
    assert parquet.status_code == 200
    table = pq.read_table(BytesIO(parquet.content))
    assert table["flags"].type == table["flag_overrides"].type == pa.uint32()
    row = table.to_pylist()[0]
    assert (row["flags"], row["flag_overrides"]) == expected
    assert table["assignment"].type == pa.int64()
    assert row["assignment"] == 2

    hdf = read.get(f"{url}.hdf5")
    assert hdf.status_code == 200
    with h5py.File(BytesIO(hdf.content)) as dataset:
        assert (dataset["flags"][0], dataset["flag_overrides"][0]) == expected
        assert dataset["assignment"][0] == 2

    assert cutout_id == measurement_id == measurement["measurement_id"]
    stored_cutout = read.portal.call(
        read_app.database_backend.cutouts.retrieve_cutout,
        UUID(source_id),
        UUID(measurement_id),
    )
    assert (stored_cutout.flags, stored_cutout.flag_overrides) == (
        cutout["flags"],
        cutout["flag_overrides"],
    )
    assert stored_cutout.assignment == 2
    image = read.get(
        f"/cutouts/flux/{source_id}/{measurement_id}", params={"ext": "fits"}
    )
    assert image.status_code == 200
    assert "X-Flags" not in image.headers
    assert "X-Flag-Overrides" not in image.headers


def test_cutout_for_pending_detection(clients, measurement):
    ingest, read = clients
    measurement["assignment"] = PhotometryAssignment.UNASSIGNED
    cutout = {
        **{
            key: measurement[key]
            for key in ("source_id", "time", "frequency", "module", "assignment")
        },
        "units": "mJy",
        "data": [[1.0, 2.0]],
    }
    response = ingest.put(
        "/observations/", json={"flux_measurement": measurement, "cutout": cutout}
    )
    assert response.is_success, response.text

    url = f"/cutouts/flux/{measurement['source_id']}/{measurement['measurement_id']}"
    params = {"ext": "png"}
    assert read.get(url, params=params).status_code == 404

    image = read.get(url, params={**params, "unassigned": "true"})
    assert image.is_success, image.text
    assert image.headers["content-type"] == "image/png"


def test_candidate_cutout_requires_review_scope(measurement):
    app = mock_global_setup(FastAPI(), grants=["lcs:read"])
    app.include_router(cutouts_router)
    app.dependency_overrides[get_backend] = lambda: None

    url = f"/cutouts/flux/{measurement['source_id']}/{measurement['measurement_id']}"
    with TestClient(app) as client:
        image = client.get(url, params={"ext": "png", "unassigned": "true"})
    assert image.status_code == 403


def test_parquet_upload_preserves_masks(clients, measurement):
    ingest, read = clients
    measurement["assignment"] = 4
    stream = BytesIO()
    pq.write_table(pa.Table.from_pylist([measurement]), stream)
    response = ingest.post(
        "/observations/parquet",
        files={"file": ("upload.parquet", stream.getvalue())},
    )
    assert response.status_code == 200, response.text

    response = read.get(f"/lightcurves/{measurement['source_id']}.csv")
    assert response.status_code == 200
    rows = list(csv.DictReader(StringIO(response.text)))
    assert [int(row["assignment"]) for row in rows] == [4]
    assert [(int(row["flags"]), int(row["flag_overrides"])) for row in rows] == [
        (measurement["flags"], measurement["flag_overrides"])
    ]


def test_resume_adds_missing_cutout_and_keeps_flux(tmp_path, monkeypatch, measurement):
    monkeypatch.setattr(settings, "backend_type", "sqlite")
    monkeypatch.setattr(settings, "sqlite_path", tmp_path / "observations.sqlite")
    measurement["assignment"] = 1
    instrument = {
        "frequency": measurement["frequency"],
        "module": measurement["module"],
        "instrument": "ACT",
        "telescope": "ACT",
        "details": {},
    }
    cutout = {
        **{
            key: measurement[key]
            for key in (
                "measurement_id",
                "source_id",
                "time",
                "frequency",
                "module",
                "assignment",
            )
        },
        "units": "mJy",
        "data": [[1.0]],
    }
    batch = "/observations/batch?resume=true"

    with (
        TestClient(ingest_app) as ingest,
        TestClient(read_app) as read,
    ):
        source = {key: measurement[key] for key in ("source_id", "ra", "dec")}
        assert ingest.put("/sources/", json=source).is_success
        for _ in range(2):
            assert ingest.put("/instruments/?resume=true", json=instrument).is_success
        assert ingest.put(batch, json={"flux_measurements": [measurement]}).is_success

        source_id = measurement["source_id"]
        decision = read.post(
            "/unassigned/decision",
            json={
                "source_id": source_id,
                "expected_version": 1,
                "outcome": "novel",
                "reviewer": "test-reviewer",
                "novel_name": "Reviewed ACT source",
            },
        )
        assert decision.is_success, decision.text

        replay = {
            "flux_measurements": [{**measurement, "flux": 9}],
            "cutouts": [cutout],
        }
        for _ in range(2):
            response = ingest.put(batch, json=replay)
            assert response.is_success, response.text

        fluxes = read.get(f"/unassigned/flux/{source_id}").json()
        assert [
            (row["measurement_id"], row["flux"], row["assignment"]) for row in fluxes
        ] == [(measurement["measurement_id"], measurement["flux"], 2)]
        stored_cutout = read.portal.call(
            read_app.database_backend.cutouts.retrieve_cutout,
            UUID(source_id),
            UUID(measurement["measurement_id"]),
        )
        assert stored_cutout.measurement_id == UUID(measurement["measurement_id"])
        assert stored_cutout.assignment == 2


def test_empty_parquet_download_can_be_uploaded(clients):
    ingest, read = clients
    download = read.get(f"/lightcurves/{uuid4()}.parquet")
    assert download.status_code == 200, download.text
    table = pq.read_table(BytesIO(download.content))
    assert table.num_rows == 0
    assert table.column_names == list(FluxMeasurement.model_fields)
    assert table["flags"].type == table["flag_overrides"].type == pa.uint32()
    response = ingest.post(
        "/observations/parquet",
        files={"file": ("empty.parquet", download.content)},
    )
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("strategy", ["frequency", "instrument"])
def test_binned_and_unbinned_quality_flags(clients, measurement, strategy):
    ingest, read = clients
    overridden = {
        **measurement,
        "measurement_id": str(uuid4()),
        "time": "2026-01-01T01:00:00Z",
        "flux": 10,
        "flags": 8,
        "flag_overrides": 8,
        "assignment": 2,
    }
    response = ingest.put(
        "/observations/batch", json={"flux_measurements": [measurement, overridden]}
    )
    assert response.status_code == 200, response.text

    url = f"/lightcurves/{measurement['source_id']}"
    params = {"selection_strategy": strategy}
    raw = read.get(f"{url}/unbinned", params=params)
    assert raw.status_code == 200, raw.text
    (raw_curve,) = raw.json()["lightcurves"].values()
    assert {
        measurement_id: (flags, flag_overrides, assignment)
        for measurement_id, flags, flag_overrides, assignment in zip(
            raw_curve["measurement_id"],
            raw_curve["flags"],
            raw_curve["flag_overrides"],
            raw_curve["assignment"],
            strict=True,
        )
    } == {
        row["measurement_id"]: (
            row["flags"],
            row["flag_overrides"],
            row.get("assignment", 0),
        )
        for row in [measurement, overridden]
    }

    binned = read.get(
        f"{url}/binned",
        params={
            **params,
            "start_time": "2026-01-01T00:00:00Z",
            "end_time": "2026-01-02T00:00:00Z",
            "binning_strategy": "1 day",
        },
    )
    assert binned.status_code == 200, binned.text
    (binned_curve,) = binned.json()["lightcurves"].values()
    assert binned_curve["flux"] == [overridden["flux"]]

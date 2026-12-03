import csv
from io import BytesIO, StringIO
from uuid import UUID, uuid4

import h5py
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient
from lightcurvedb.config import settings
from lightcurvedb.models.flux import FluxMeasurement

from lightgest.api import app as ingest_app
from lightserve.api import app as read_app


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
    cutout = {
        **{
            key: measurement[key]
            for key in ("source_id", "time", "frequency", "module")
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

    csv_download = read.get(f"{url}.csv")
    assert csv_download.status_code == 200
    row = next(csv.DictReader(StringIO(csv_download.text)))
    assert (int(row["flags"]), int(row["flag_overrides"])) == expected

    parquet = read.get(f"{url}.parquet")
    assert parquet.status_code == 200
    table = pq.read_table(BytesIO(parquet.content))
    assert table["flags"].type == table["flag_overrides"].type == pa.uint32()
    row = table.to_pylist()[0]
    assert (row["flags"], row["flag_overrides"]) == expected

    hdf = read.get(f"{url}.hdf5")
    assert hdf.status_code == 200
    with h5py.File(BytesIO(hdf.content)) as dataset:
        assert (dataset["flags"][0], dataset["flag_overrides"][0]) == expected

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
    image = read.get(
        f"/cutouts/flux/{source_id}/{measurement_id}", params={"ext": "fits"}
    )
    assert image.status_code == 200
    assert "X-Flags" not in image.headers
    assert "X-Flag-Overrides" not in image.headers


def test_parquet_upload_validates_masks(clients, measurement):
    ingest, read = clients
    table = pa.Table.from_pylist(
        [
            {
                **measurement,
                "flags": pa.scalar(1 << 31, type=pa.uint32()),
                "flag_overrides": pa.scalar(1, type=pa.uint32()),
            }
        ]
    )
    index = table.schema.get_field_index("flag_overrides")
    for upload, status_code in [
        (table.drop(["flags"]), 400),
        (table.set_column(index, "flag_overrides", pa.array([1])), 400),
        (table.set_column(index, "flag_overrides", pa.nulls(1, type=pa.uint32())), 400),
        (table, 200),
    ]:
        stream = BytesIO()
        pq.write_table(upload, stream)
        response = ingest.post(
            "/observations/parquet",
            files={"file": ("upload.parquet", stream.getvalue())},
        )
        assert response.status_code == status_code, response.text

    response = read.get(f"/lightcurves/{measurement['source_id']}.csv")
    assert response.status_code == 200
    rows = list(csv.DictReader(StringIO(response.text)))
    assert [(int(row["flags"]), int(row["flag_overrides"])) for row in rows] == [
        (1 << 31, 1)
    ]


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


def test_batch_requires_integer_masks(clients, measurement):
    ingest, _ = clients
    for value, status_code in [("1", 422), (0xFFFFFFFF, 200)]:
        response = ingest.put(
            "/observations/batch",
            json={"flux_measurements": [{**measurement, "flag_overrides": value}]},
        )
        assert response.status_code == status_code, response.text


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
        measurement_id: (flags, flag_overrides)
        for measurement_id, flags, flag_overrides in zip(
            raw_curve["measurement_id"],
            raw_curve["flags"],
            raw_curve["flag_overrides"],
            strict=True,
        )
    } == {
        row["measurement_id"]: (row["flags"], row["flag_overrides"])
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

"""The astronomy client reads LightServe and writes LightGest against one database."""

import sqlite3
from contextlib import closing
from uuid import uuid4

import astropy.units as u
import httpx
import pytest
from astropy.coordinates import ICRS
from astropy.table import Table
from astropy.time import Time
from astroquery.simbad import SimbadClass
from fastapi.testclient import TestClient
from lightcurvedb.config import settings
from lightcurvedb.models.exceptions import CatalogConflict, CatalogNotFound
from lightcurvedb.models.source import Source
from lightcurvedb.toolkit.sources.actfits import ingest_fits_file
from socat.client.http import Client
from socat.client.settings import SOCatClientSettings

from lightgest.api import app as ingest_app
from lightserve.api import app as read_app


@pytest.fixture
def services(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "backend_type", "sqlite")
    monkeypatch.setattr(settings, "sqlite_path", tmp_path / "catalog.sqlite")
    with (
        TestClient(read_app, base_url="http://read") as read,
        TestClient(ingest_app, base_url="http://ingest") as ingest,
    ):

        def dispatch(request):
            service = {"read": read, "ingest": ingest}[request.url.host]
            return service.request(
                request.method,
                str(request.url),
                content=request.content,
                headers=request.headers,
            )

        catalog = Client(
            "http://read",
            ingest_hostname="http://ingest",
            transport=httpx.MockTransport(dispatch),
        )
        yield catalog, read, ingest


def test_client_settings_for_a_shared_gateway(monkeypatch):
    monkeypatch.setenv("SOCAT_CLIENT_CLIENT_TYPE", "http")
    monkeypatch.setenv("SOCAT_CLIENT_HOSTNAME", "https://example.test/catalog/")
    monkeypatch.setenv("SOCAT_CLIENT_BEARER_TOKEN", "catalog-access")
    catalog = SOCatClientSettings().client
    service = {"service_id": str(uuid4()), "name": "Simbad", "config": {}}

    def gateway(request):
        assert request.url == "https://example.test/catalog/astroquery-services/"
        assert request.headers["authorization"] == "Bearer catalog-access"
        return httpx.Response(
            200, json=[service] if request.method == "GET" else service
        )

    catalog.transport = httpx.MockTransport(gateway)
    registered = catalog.create_service(name="Simbad", config={})
    assert catalog.get_all_services() == [registered]


def test_download_socat_for_local_processing(services, tmp_path, monkeypatch):
    catalog, read, _ = services
    position = ICRS(359 * u.deg, 5 * u.deg)
    fixed = catalog.create_source(
        name="ACT source",
        position=position,
        flux=8 * u.mJy,
        flags={"monitored": True},
        extra={"notes": ["ACT"]},
    )
    ceres = catalog.create_sso(name="Ceres", MPC_id=1, flags={"pointing": True})
    epoch = Time("2025-01-01", scale="utc")
    point = catalog.create_ephem(
        sso_id=ceres.sso_id,
        MPC_id=1,
        name="Ceres",
        time=epoch,
        position=position,
        flux=0 * u.mJy,
    )
    service = catalog.create_service(name="Simbad", config={"name_col": "main_id"})

    download = read.get("/socat.sqlite")
    download.raise_for_status()
    assert download.headers["content-type"] == "application/vnd.sqlite3"
    assert (
        download.headers["content-disposition"] == 'attachment; filename="socat.sqlite"'
    )
    path = tmp_path / "socat.sqlite"
    path.write_bytes(download.content)
    with closing(sqlite3.connect(path)) as db:
        tables = db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
        assert {name for (name,) in tables} == {
            "sources",
            "solarsystem_objects",
            "moving_sources",
            "astroquery_services",
        }
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

    monkeypatch.setenv("SOCAT_CLIENT_CLIENT_TYPE", "db")
    monkeypatch.setenv("SOCAT_MODEL_DATABASE_TYPE", "sqlite")
    monkeypatch.setenv("SOCAT_MODEL_DATABASE_NAME", str(path))
    local = SOCatClientSettings().client
    with local.storage:
        assert local.get_source(source_id=fixed.source_id) == fixed
        assert local.get_sso(sso_id=ceres.sso_id) == ceres
        assert local.get_ephem_points(
            sso_id=ceres.sso_id, t_min=epoch, t_max=epoch
        ) == [point]
        assert local.get_all_services() == [service]


def test_download_socat_discards_failed_export(services, monkeypatch):
    _, read, _ = services
    destinations = []

    async def conflicting_export(path):
        path.touch()
        destinations.append(path)
        raise CatalogConflict("The source catalog changed during export")

    monkeypatch.setattr(
        read_app.database_backend.sources, "export_sqlite", conflicting_export
    )
    download = read.get("/socat.sqlite")
    assert download.status_code == 409
    assert download.json()["detail"] == "The source catalog changed during export"
    (path,) = destinations
    assert not path.parent.exists()


def test_shared_fixed_source(services):
    catalog, read, ingest = services
    identifier = uuid4()
    source = catalog.create_source(
        source_id=identifier,
        name="nightly",
        position=ICRS(359 * u.deg, 5 * u.deg),
        flux=0 * u.Jy,
        variable=True,
        flags={"monitored": True},
        extra={"notes": ["ACT"]},
        properties={"median_flux": {"i1_90": 2.0}},
    )
    assert source.source_id == identifier
    assert source.flux == 0 * u.mJy
    assert source == catalog.get_source(source_id=identifier)
    stored = read.get(f"/sources/{identifier}").json()
    assert stored["source_id"] == str(identifier)
    assert stored["ra"] == -1
    with pytest.raises(CatalogConflict):
        catalog.create_source(source_id=identifier, position=source.position)

    others = catalog.create_source(
        name="elsewhere", position=ICRS(10 * u.deg, 5 * u.deg)
    )
    matches = catalog.get_box_fixed(
        lower_left=ICRS(358 * u.deg, 5 * u.deg), upper_right=ICRS(1 * u.deg, 6 * u.deg)
    )
    assert matches == [source]
    assert others.source_id != source.source_id
    interval = dict(t_min=Time("2025-01-01"), t_max=Time("2025-01-02"))
    assert [s.source for s in catalog.get_monitored_sources(**interval)] == [source]
    assert not catalog.get_pointing_sources(**interval)
    changed = catalog.update_source(
        source_id=identifier,
        name="calibrator",
        flux=2 * u.Jy,
        position=ICRS(1 * u.deg, -42 * u.deg),
        flags={"monitored": False, "pointing": True},
    )
    assert changed.position.ra.deg == 1
    assert changed.position.dec.deg == -42
    assert changed.flux.to_value(u.mJy) == 2000
    assert changed.extra == source.extra
    assert changed.variable and changed.pointing and not changed.monitored
    assert [s.source for s in catalog.get_pointing_sources(**interval)] == [changed]
    catalog.delete_source(source_id=identifier)
    with pytest.raises(CatalogNotFound):
        catalog.get_source(source_id=identifier)
    with pytest.raises(CatalogNotFound):
        catalog.update_source(source_id=identifier, name="missing")
    assert ingest.delete(f"/sources/{identifier}").status_code == 404


def test_list_sources_with_catalog_photometry(services):
    _, read, ingest = services
    observed_id = str(uuid4())
    catalog_only_id = str(uuid4())
    for source_id in (observed_id, catalog_only_id):
        ingest.put(
            "/sources/", json={"source_id": source_id, "ra": 0, "dec": 0}
        ).raise_for_status()

    ingest.put(
        "/instruments/",
        json={
            "frequency": 150,
            "module": "i1",
            "instrument": "ACT",
            "telescope": "ACT",
            "details": {},
        },
    ).raise_for_status()
    ingest.put(
        "/observations/batch",
        json={
            "flux_measurements": [
                {
                    "measurement_id": str(uuid4()),
                    "source_id": observed_id,
                    "time": "2019-06-10T00:00:00Z",
                    "frequency": 150,
                    "module": "i1",
                    "ra": 0,
                    "dec": 0,
                    "ra_uncertainty": None,
                    "dec_uncertainty": None,
                    "flux": 1,
                    "flux_err": 0.1,
                }
            ]
        },
    ).raise_for_status()

    catalog = read.get("/sources/").raise_for_status().json()
    assert {source["source_id"] for source in catalog} == {observed_id, catalog_only_id}

    observed = read.get("/sources/", params={"observed_only": True})
    assert [source["source_id"] for source in observed.raise_for_status().json()] == [
        observed_id
    ]

    filtered = (
        read.get(
            "/sources/",
            params={"observed_only": True, "flux_frequency": 150, "min_flux_mjy": 1},
        )
        .raise_for_status()
        .json()
    )
    assert [source["source_id"] for source in filtered] == [observed_id]
    assert filtered[0]["properties"]["median_flux"] == {"f150": 1.0}

    assert (
        read.get(
            "/sources/",
            params={"flux_frequency": 150, "flux_start": "2019-06-10T00:00:00Z"},
        ).status_code
        == 422
    )


def test_catalog_and_review_return_the_same_source(services):
    _, read, ingest = services
    source_id = str(uuid4())
    source = {
        "source_id": source_id,
        "name": "catalog reference",
        "ra": -13,
        "dec": 4,
        "extra": {"origin": "catalog", "flags": ["blind"], "reference_name": "ACT"},
        "status": "external_match",
        "version": 2,
        "first_seen": "2026-01-01T00:00:00Z",
        "last_seen": "2026-01-02T00:00:00Z",
        "reviewed_by": "reviewer",
        "reviewed_at": "2026-01-03T00:00:00Z",
        "review_metadata": {"external_evidence": {"identifier": "ACT J0000"}},
    }
    assert ingest.put("/sources/", json=source).json() == source_id
    catalog = read.get(f"/sources/{source_id}").json()
    review = read.get(f"/unassigned/{source_id}").json()
    assert review == catalog
    assert review["extra"] == source["extra"]
    assert Source.model_validate(review) == Source.model_validate(source)

    cone = {"ra": -13, "dec": 4, "status": "external_match"}
    matches = read.get("/unassigned/search", params=cone).json()
    assert [s["source_id"] for s in matches] == [source_id]
    assert read.get("/unassigned/search", params=cone | {"dec": 100}).status_code == 400
    cone["status"] = "noise"
    assert read.get("/unassigned/search", params=cone).json() == []

    copied = review | {"source_id": str(uuid4())}
    assert ingest.put("/sources/batch", json=[copied]).json() == [copied["source_id"]]
    assert read.get(f"/unassigned/{copied['source_id']}").json() == copied


def test_source_ingest_rejects_duplicate_fields(services):
    _, read, ingest = services
    source_id = str(uuid4())
    source = {"ra": 10, "dec": 20, "source_id": source_id, "extra": {"origin": "map"}}
    for fields in (
        {"candidate_ra": 30, "candidate_dec": 40},
        {"candidate_extra": {"origin": "other"}},
    ):
        payload = source | fields
        assert ingest.put("/sources/", json=payload).status_code == 422
        assert ingest.put("/sources/batch", json=[payload]).status_code == 422
    assert read.get(f"/sources/{source_id}").status_code == 404


def test_fits_ingest_over_http(services, tmp_path):
    catalog, _, _ = services
    path = tmp_path / "point_sources.fits"
    Table(
        {
            "name": ["faint", "monitored", "bright"],
            "raDeg": [10.0, 11.0, 12.0],
            "decDeg": [0.0, 0.0, 0.0],
            "fluxJy": [0.001, 0.02, 0.3],
        }
    ).write(path)
    assert ingest_fits_file(catalog, path) == 3
    sources = catalog.get_box_fixed(
        lower_left=ICRS(9 * u.deg, -1 * u.deg), upper_right=ICRS(13 * u.deg, 1 * u.deg)
    )
    assert {s.name: (s.monitored, s.pointing) for s in sources} == {
        "faint": (False, False),
        "monitored": (True, False),
        "bright": (True, True),
    }


def test_fixed_source_patch_preserves_position(services):
    catalog, _, ingest = services
    source = catalog.create_source(
        name="target", position=ICRS(17 * u.deg, 2 * u.deg), flux=5 * u.mJy
    )
    path = f"/sources/{source.source_id}"
    for coordinate in ("ra", "dec"):
        response = ingest.patch(path, json={coordinate: None, "name": "lost"})
        assert response.status_code == 422
        assert catalog.get_source(source_id=source.source_id) == source
    response = ingest.patch(path, json={"dec": 3, "name": None, "flux_mjy": None})
    response.raise_for_status()
    updated = catalog.get_source(source_id=source.source_id)
    assert updated.position.ra.deg == 17 and updated.position.dec.deg == 3
    assert updated.name is None and updated.flux is None


def test_moving_objects_and_time_boxes(services):
    catalog, _, _ = services
    ceres = catalog.create_sso(name="Ceres", MPC_id=1, flags={"pointing": True})
    davida = catalog.create_sso(name="Davida", MPC_id=511)
    assert catalog.get_sso_name(name=ceres.name) == [ceres]
    assert catalog.get_sso_MPC_id(MPC_id=511) == [davida]
    updated = catalog.update_sso(sso_id=davida.sso_id, name="Diotima", MPC_id=423)
    assert catalog.get_sso(sso_id=davida.sso_id) == updated

    epoch = Time("2025-01-01", scale="utc")
    position = ICRS(359 * u.deg, 4 * u.deg)
    point = catalog.create_ephem(
        sso_id=ceres.sso_id,
        name="Ceres",
        MPC_id=1,
        time=epoch.tdb,
        position=position,
        flux=0 * u.Jy,
    )
    assert point.time.utc.isot == epoch.utc.isot
    assert point.position.separation(position).deg == 0
    assert point.flux == 0 * u.mJy
    assert point == catalog.get_ephem(ephem_id=point.ephem_id)
    later = catalog.create_ephem(
        sso_id=davida.sso_id,
        name="Diotima",
        MPC_id=423,
        time=epoch + 1 * u.day,
        position=position,
    )
    bounds = dict(
        lower_left=ICRS(358 * u.deg, 3 * u.deg), upper_right=ICRS(1 * u.deg, 5 * u.deg)
    )
    assert catalog.get_box_sso(**bounds, t_min=epoch, t_max=epoch) == [ceres]
    assert [
        m.source for m in catalog.get_pointing_sources(t_min=epoch, t_max=epoch)
    ] == [ceres]
    assert catalog.get_ephem_points(sso_id=ceres.sso_id, t_min=epoch, t_max=epoch) == [
        point
    ]
    assert catalog.get_ephem_by_sso_id(sso_id=davida.sso_id) == [later]
    changed = catalog.update_ephem(ephem_id=point.ephem_id, flux=3 * u.Jy)
    assert changed.name == "Ceres" and changed.MPC_id == 1
    assert changed.flux.to_value(u.mJy) == 3000
    with pytest.raises(httpx.HTTPStatusError):
        catalog.update_ephem(ephem_id=point.ephem_id, name="Diotima", flux=1 * u.Jy)
    assert catalog.get_ephem(ephem_id=point.ephem_id) == changed
    catalog.delete_ephem(ephem_id=later.ephem_id)
    assert not catalog.get_ephem_by_sso_id(sso_id=davida.sso_id)
    catalog.delete_sso(sso_id=ceres.sso_id)
    with pytest.raises(CatalogNotFound):
        catalog.get_ephem(ephem_id=point.ephem_id)
    with pytest.raises(CatalogNotFound):
        catalog.get_sso(sso_id=ceres.sso_id)


def test_moving_photometry_identity_is_excluded_from_fixed_queries(services):
    catalog, read, ingest = services
    obj = catalog.create_sso(name="Ceres", MPC_id=1)
    source_id = str(obj.sso_id)
    ingest.put(
        "/sources/", json={"source_id": source_id, "ra": 0, "dec": 0}
    ).raise_for_status()
    assert read.get(f"/sources/{source_id}").json()["source_id"] == source_id
    with pytest.raises(CatalogNotFound):
        catalog.get_source(source_id=obj.sso_id)
    with pytest.raises(CatalogNotFound):
        catalog.delete_source(source_id=obj.sso_id)
    assert catalog.get_sso(sso_id=obj.sso_id) == obj
    catalog.delete_sso(sso_id=obj.sso_id)
    retained = read.get(f"/sources/{source_id}").json()
    assert retained["source_id"] == source_id
    assert retained["ra"] is None and retained["dec"] is None


def test_registered_services_and_external_queries(services, monkeypatch):
    catalog, read, _ = services
    config = {
        "name_col": "main_id",
        "ra_col": "RAJ2000",
        "dec_col": "DEJ2000",
        "flux_col": "I",
    }
    service = catalog.create_service(name="Simbad", config=config)
    assert catalog.get_service_name(name="Simbad") == [service]
    assert catalog.get_all_services() == [service]
    assert catalog.get_service(service_id=service.service_id) == service

    def result():
        return Table(
            {
                "main_id": ["M1"],
                "RAJ2000": [6] * u.arcmin,
                "DEJ2000": [60] * u.deg,
                "I": [0.5] * u.Jy,
            }
        )

    def query_object(self, name):
        assert name == "M1"
        return result()

    def query_region(self, position, radius):
        assert position.ra.deg == 359.9 and position.dec.deg == 60.0
        assert radius == 10 * u.arcmin
        return result()

    monkeypatch.setattr(SimbadClass, "query_object", query_object)
    monkeypatch.setattr(SimbadClass, "query_region", query_region)
    source = catalog.create_name(name="M1", astroquery_service="Simbad")
    assert source.position.ra.deg == pytest.approx(0.1)
    assert source.position.dec.deg == 60 and source.flux.to_value(u.mJy) == 500
    matches = read.get(
        "/astroquery-services/cone", params={"ra": 359.9, "dec": 60, "radius": 10}
    )
    matches.raise_for_status()
    (match,) = matches.json()
    assert match["name"] == "M1" and match["provider"] == "Simbad"
    assert match["distance"] == pytest.approx(0.1, abs=1e-6)
    assert match["flux"] == 500
    updated = catalog.update_service(service_id=service.service_id, name="VizieR")
    assert updated.config == service.config and updated.name == "VizieR"
    catalog.delete_service(service_id=service.service_id)
    with pytest.raises(CatalogNotFound):
        catalog.get_service(service_id=service.service_id)

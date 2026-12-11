Lightserve
==========

A lightcurve server, backed by lightcurvedb.

Install from the LightServe checkout alongside the matching LightcurveDB
checkout that provides historical extraction.

```
uv pip install -e "../lightcurvedb[source-tools]" -e ".[dev,ephemeral]"
```

Run an ephemeral server with

```
lightserve-ephemeral
```

Check out the docs at

```
localhost:8000/docs
```

## Source catalog

LightServe reads and LightGest writes the same LightcurveDB source catalog.
Configure both applications with the same `LIGHTCURVEDB_*` database settings.
LightServe uses `lcs:read` for queries. LightGest uses `lcs:create` for
creation and updates and `lcs:delete` for deletion. Each application publishes
its request and response schemas at `/docs`.

`GET /sources/{source_id}` and `GET /unassigned/{source_id}` return the same
`Source` for a candidate. The review route requires `lcs:review`.
SOCat and LightcurveDB use the same `source_id` UUID. `ra` and `dec` give the
source position, and `extra` contains source metadata including flags and cross-matches.
Each detection retains its measured coordinates on its flux record. The review
cone searches those measurements when a source has no fixed position.
Both routes retain the observation span, review status and version, reviewer,
decision time and evidence. A source returned by either route can be used as
the body of a source creation request in another database.

`POST /unassigned/merge` and `POST /unassigned/decision` record the authenticated
SOAuth username as the reviewer. Clients can omit `reviewer` from the request.

| Resource | LightServe queries | LightGest mutations |
| --- | --- | --- |
| `/sources/` | Get by UUID, search `/sources/box`, or select `/sources/flagged/monitored` and `/sources/flagged/pointing` | PUT a source, PATCH or DELETE its UUID, or POST `/sources/resolve` to register an object by name |
| `/solar-system-objects/` | List objects, filter by name or MPC number, get by UUID, or search `/solar-system-objects/box` | PUT an object, PATCH or DELETE its UUID |
| `/ephemerides/` | Get a point by UUID, or list `/solar-system-objects/{sso_id}/ephemerides` in time order | PUT a point, PATCH or DELETE its UUID |
| `/astroquery-services/` | Get by UUID, list services, filter by name, or query registered services at `/astroquery-services/cone` | PUT a service and its column configuration, PATCH or DELETE its UUID |

`GET /sources/` lists all sources by default. Use
`GET /sources/?observed_only=true` to list sources with at least one catalog
flux measurement at any date.

Sky boxes use inclusive ICRS coordinates in degrees. Right ascension bounds
are in `[0, 360)`. An upper bound smaller than the lower bound crosses zero.
Ephemeris queries accept timezone-aware `t_min` and `t_max` and include both
endpoints. Each point includes its parent object's name and Minor Planet
Center number and its optional flux density in mJy. The remote cone search
takes a radius in arcminutes and returns angular separations in degrees.

### Download SOCat for local processing

`GET /socat.sqlite` requires `lcs:read` and returns a fresh SQLite file with
`sources`, `solarsystem_objects`, `moving_sources`, and `astroquery_services`.
On the pipeline host, download the catalog and select it as the local SOCat
database before running SOTRPLib.

```sh
curl --fail --show-error --output socat.sqlite \
  --header "Authorization: Bearer ${LIGHTSERVE_TOKEN}" \
  "${LIGHTSERVE_URL%/}/socat.sqlite"
export SOCAT_CLIENT_CLIENT_TYPE=db
export SOCAT_MODEL_DATABASE_TYPE=sqlite
export SOCAT_MODEL_DATABASE_NAME="$PWD/socat.sqlite"
```

With Parquet storage, a concurrent catalog update can return HTTP 409. If
the response identifies an interrupted solar-system object deletion, a
catalog operator can retry that deletion before the next download.

## Observation assignment

LightGest accepts an integer `assignment` on each flux measurement and cutout.
Catalog downloads in CSV, HDF5 and Parquet include `0` for forced photometry,
`2` for detections assigned by review and `4` for assigned detections whose
review history was removed. `GET /unassigned/flux/{source_id}` returns pending
detections (`1`), detections assigned by review (`2`) and noise (`3`). Omitting
`assignment` on an observation upload defaults to forced photometry.

## Historical extraction

To run historical forced photometry while confirming a novel transient, send
`POST /unassigned/decision` with `outcome` set to `novel` and
`queue_historical_extraction` set to `true`. The review response includes a
`historical_extraction_id` when the run is queued. The candidate decision and
queue entry are stored together.

| LightServe route | Result |
| --- | --- |
| `GET /historical-extractions/{extraction_id}` | Return the source ID, timestamps, run status (`queued`, `running`, `completed`, or `failed`) and any last error. |
| `POST /historical-extractions/{extraction_id}/retry` | Requeue a failed run under the same ID and return `202 Accepted`. Other statuses or a concurrent update return `409 Conflict`. |

All three operations require `lcs:review`. An unknown extraction ID returns
`404 Not Found`. Extraction requests on SQLite or Parquet return
`501 Not Implemented`. Reviews without extraction remain available.

The workspace Compose build supplies the matching LightcurveDB checkout to
LightServe. Initialize its PostgreSQL or TimescaleDB schema before starting
the worker. Run the sotrplib worker with the same `LIGHTCURVEDB_*` settings
as LightServe, on a host that can connect to that database and read the
registered FITS files. Keep the report directory persistent across retries.

```bash
python -m sotrplib.historical_extraction --run-root /path/to/extraction-runs --poll-seconds 10
```

## Map catalog

LightGest registers, replaces and deletes map catalog records. LightServe
returns the records and their relationships. Product paths are metadata.
Both applications use the same LightcurveDB backend and the same read,
create and delete scopes as the source catalog.

| Records | Collection paths |
| --- | --- |
| Depth-one maps, coadds and input observations | `/maps/`, `/maps/coadds/`, `/maps/observations/` |
| Atomic maps and coadds | `/maps/atomic/`, `/maps/atomic-coadds/` |
| Planet maps, map fits and per-detector TOD fits | `/maps/planet/`, `/maps/planet-fits/`, `/maps/planet-tod-fits/` |
| Processing status, pointing fits, pipeline metadata and sky tiles | `/maps/processing-status/`, `/maps/pointing-residuals/`, `/maps/pipeline-information/`, `/maps/sky-coverage/` |
| Links between inputs and products | `/maps/links/observation-map/`, `/maps/links/map-coadd/`, `/maps/links/atomic-coadd/`, `/maps/links/coadd-coadd/` |

Use `PUT` on a LightGest collection to register a record and receive its
identifiers. Use `GET` on the corresponding LightServe collection to list
records or filter by exact scalar field values, such as `/maps/?frequency=f090`.
For a single item, use `GET`, `PUT` with the full record, or `DELETE`.
Integer and UUID keys appear in the path. For example,
`/maps/links/observation-map/{tod_id}/{map_id}` identifies one input link.
For a planet map or fit, append `/record` to the collection name and pass
`obs_id`, `telescope`, `freq_channel`, `wafer` and `source` as query parameters.
A planet TOD fit also requires `detid`. URL-encode these values when they
contain spaces, slashes or other reserved characters.
Missing records return 404. Duplicate records and invalid references return
409. Deleting a map also removes its dependent catalog links and metadata.

| LightServe extraction route | Result |
| --- | --- |
| `GET /maps/at-position?ra=359&dec=2` | Depth-one maps whose registered ten-degree coverage tile contains the ICRS position. Coordinates are in degrees. Signed and unsigned right ascension are accepted. A tile match gives approximate coverage. |
| `GET /maps/by-observation?obs_id=scan-1&obs_id=scan-2` | Maps grouped by SO observation ID. A registered observation with no linked maps has an empty list. An unknown ID returns 404. |
| `GET /maps/{map_id}/observations` | Full input TOD records ordered by their numeric `tod_id`. A registered map without inputs returns an empty list. An unknown map returns 404. |

## Tag and push a stable release

The [build-and-push workflow](./.github/workflows/build-and-push.yml) builds and pushes the `latest` image on every push to `main`. Stable releases use version tags in the form `vMAJOR.MINOR.PATCH`, such as `v0.1.0`.

First, make sure you are tagging the commit you want to release. Then create and push the tag:

```bash
git tag -a v0.1.0 -m "Release v0.1.0"
git push origin v0.1.0
```

Pushing the tag triggers GitHub Actions to build and push a multi-platform image to GHCR. For the upstream repository, the image is published as:

```text
ghcr.io/simonsobs/lightserve:v0.1.0
```

Check the repository's **Actions** tab to confirm that the build succeeded.

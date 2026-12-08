import io

import h5py
import pyarrow as pa
import pyarrow.parquet as pq
from lightcurvedb.models.flux import FluxMeasurement
from pydantic_csv import BasemodelCSVWriter


def _transform_flux_measurements_to_parquet(
    data: list[FluxMeasurement], handle: io.BytesIO
):
    """
    Transform a list of flux measurements to Parquet format, using pyarrow
    directly.

    Arguments
    ---------
    data: list[FluxMeasurement]
        List of flux measurements
    handle: io.BytesIO
        Binary stream to write to (managed by caller)
    """

    time_type = pa.scalar(data[0].time).type if data else pa.timestamp("us", tz="UTC")
    schema = pa.schema(
        [
            ("measurement_id", pa.string()),
            ("frequency", pa.int64()),
            ("module", pa.string()),
            ("source_id", pa.string()),
            ("time", time_type),
            ("ra", pa.float64()),
            ("dec", pa.float64()),
            ("ra_uncertainty", pa.float64()),
            ("dec_uncertainty", pa.float64()),
            ("flux", pa.float64()),
            ("flux_err", pa.float64()),
            ("extra", pa.struct([("flags", pa.list_(pa.string()))])),
            ("flags", pa.uint32()),
            ("flag_overrides", pa.uint32()),
            ("assignment", pa.int64()),
        ]
    )
    rows = [
        {
            **measurement.model_dump(),
            "measurement_id": str(measurement.measurement_id),
            "source_id": str(measurement.source_id),
        }
        for measurement in data
    ]
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), handle)


def _transform_flux_measurements_to_csv(
    data: list[FluxMeasurement], handle: io.StringIO
):
    """
    Transform a list of flux measurements to CSV format.

    Arguments
    ---------
    data: list[FluxMeasurement]
        List of flux measurements
    handle: io.StringIO
        String stream to write to (managed by caller)
    """

    if not data:
        return

    writer = BasemodelCSVWriter(handle, data=data, model=FluxMeasurement)
    writer.write()

    return


def _transform_flux_measurements_to_hdf5(
    data: list[FluxMeasurement], handle: io.BytesIO
):
    """
    Transform a list of flux measurements to HDF5 format.

    Arguments
    ---------
    data: list[FluxMeasurement]
        List of flux measurements
    handle: io.BytesIO
        Binary stream to write to (managed by caller)
    """

    if not data:
        return

    rows = [measurement.model_dump() for measurement in data]
    dtypes = {"flags": "uint32", "flag_overrides": "uint32", "assignment": "int64"}
    with h5py.File(handle, "w") as hf:
        for field in FluxMeasurement.model_fields:
            values = [row[field] for row in rows]
            if field in ("measurement_id", "source_id"):
                values = [str(value) for value in values]
            elif field == "time":
                values = [value.isoformat() for value in values]
            elif field == "extra":
                values = [str(value) if value is not None else "" for value in values]
            elif field in ("ra_uncertainty", "dec_uncertainty"):
                values = [float("nan") if value is None else value for value in values]
            hf.create_dataset(field, data=values, dtype=dtypes.get(field))

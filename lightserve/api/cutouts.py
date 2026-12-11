"""
Endpoints to get cutouts corresponding to specific observations.
"""

import io
from pathlib import Path
from typing import Any, BinaryIO, Literal, Optional, Union
from uuid import UUID

import matplotlib.pyplot as plt
import numpy as np
from astropy.io import fits
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi import (
    Path as FastAPIPath,
)
from lightcurvedb.models.exceptions import CutoutNotFoundException
from matplotlib.colors import LogNorm
from pydantic import BaseModel, Field

from lightserve.database import DatabaseBackend

from .auth import has_required_scope, requires

cutouts_router = APIRouter(prefix="/cutouts", tags=["Cutouts"])


class RenderOptions(BaseModel):
    cmap: str = Field(default="viridis")
    "Color map to use for rendering, defaults to 'viridis', and may not be used if RGBA buffers are provided."
    vmin: Optional[float] = Field(default=None)
    "Color map range minimum. Defaults to the cutout's own minimum value -- a fixed "
    "value can't be right across cutouts, since different sources/instruments store "
    "thumbnail pixel data in different flux units (Jy, mJy, ...)."
    vmax: Optional[float] = Field(default=None)
    "Color map range maximum. Defaults to the cutout's own maximum value, for the "
    "same reason as vmin."
    log_norm: bool = Field(default=False)
    "Whether to use a log normalization, defaults to False."
    clip: bool = Field(default=True)
    "Whether to clip values outside of the range, defaults to True."

    def norm(self, buffer: np.ndarray) -> plt.Normalize:
        vmin = self.vmin if self.vmin is not None else float(np.nanmin(buffer))
        vmax = self.vmax if self.vmax is not None else float(np.nanmax(buffer))
        if self.log_norm:
            return LogNorm(vmin=vmin, vmax=vmax, clip=self.clip)
        else:
            return plt.Normalize(vmin=vmin, vmax=vmax, clip=self.clip)


class Renderer:
    format: Optional[str]
    "Format to render images to, defaults to 'webp'."
    pil_kwargs: Optional[dict[str, Any]]
    "Keyword arguments to pass to PIL for rendering, defaults to None."

    def __init__(
        self,
        format: Optional[str] = "webp",
        pil_kwargs: Optional[dict[str, Any]] = None,
    ):
        self.format = format
        self.pil_kwargs = pil_kwargs

        return

    def render(
        self,
        fname: Union[str, Path, BinaryIO],
        buffer: np.ndarray,
        render_options: RenderOptions,
    ):
        """
        Renders the buffer to the given file.

        Parameters
        ----------
        fname : Union[str, Path, BinaryIO]
            Output for the rendering.
        buffer : np.ndarray
            Buffer to render to disk or IO.
        render_options : RenderOptions
            Options for rendering.

        Notes
        -----

        Buffer is transposed in x, y to render correctly within this function.
        """

        if buffer.ndim == 2:
            # Render with colour mapping, this is 'raw data'.
            cmap = plt.get_cmap(render_options.cmap)
            cmap.set_bad("#dddddd", 0.0)
            norm = render_options.norm(buffer)
            plt.imsave(
                fname,
                norm(buffer),
                cmap=cmap,
                pil_kwargs=self.pil_kwargs,
                format=self.format,
                # Data is pre-normalized using render_options.norm
                vmin=0.0,
                vmax=1.0,
                origin="lower",
            )
        else:
            # Direct rendering
            plt.imsave(
                fname,
                np.ascontiguousarray(buffer.swapaxes(0, 1)),
                pil_kwargs=self.pil_kwargs,
                format=self.format,
            )

        return


render_options = RenderOptions()
renderer = Renderer(format="png")


@cutouts_router.get(
    "/flux/{source_id}/{measurement_id}",
    summary="Get cutout by flux measurement id",
    description=(
        "Return a rendered cutout for a flux measurement. Requires scope lcs:read. "
        "Candidate cutouts also require lcs:review."
    ),
)
@requires("lcs:read")
async def cutouts_get_from_flux_id(
    request: Request,
    backend: DatabaseBackend,
    measurement_id: UUID = FastAPIPath(..., description="Flux measurement identifier."),
    source_id: UUID = FastAPIPath(
        ..., description="Source identifier for the measurement."
    ),
    ext: Literal["png", "fits", "hdf5"] = Query(
        ..., description="Output format for the rendered cutout."
    ),
    unassigned: bool = Query(
        False, description="Look up the cutout in the candidate's review history."
    ),
    render_options: RenderOptions = Depends(RenderOptions),
) -> Response:
    """
    Return the cutout associated with a flux measurement's ID.
    """
    if unassigned:
        has_required_scope(request, ["lcs:review"])

    try:
        cutout = await backend.cutouts.retrieve_cutout(
            source_id=source_id, measurement_id=measurement_id, unassigned=unassigned
        )
        filename = f"cutout_flux_id_{measurement_id}.{ext}"
    except CutoutNotFoundException:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Cutout not found for flux measurement {measurement_id}",
        )

    numpy_buf = np.array(cutout.data)
    if ext == "png":
        with io.BytesIO() as output:
            renderer.render(output, numpy_buf, render_options=render_options)
            content = output.getvalue()
            media_type = "image/png"
    elif ext == "fits":
        with io.BytesIO() as output:
            hdu = fits.PrimaryHDU(data=numpy_buf)
            hdu.writeto(output)
            content = output.getvalue()
            media_type = "image/fits"
    elif ext == "hdf5":
        with io.BytesIO() as output:
            import h5py

            with h5py.File(output, "w") as f:
                f.create_dataset("data", data=numpy_buf)
            content = output.getvalue()
            media_type = "application/x-hdf5"
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f"attachment; filename={filename}",
        },
    )

"""Map source catalog storage errors to responses in both HTTP applications."""

import sqlite3
from contextlib import contextmanager

import psycopg
from fastapi import HTTPException
from lightcurvedb.models.exceptions import CatalogConflict, CatalogNotFound


@contextmanager
def catalog_errors():
    """Translate missing records, reference conflicts and invalid catalog requests."""
    try:
        yield
    except (KeyError, CatalogNotFound) as error:
        raise HTTPException(404, detail=str(error)) from error
    except CatalogConflict as error:
        raise HTTPException(409, detail=str(error)) from error
    except (sqlite3.IntegrityError, psycopg.IntegrityError) as error:
        raise HTTPException(
            409, detail="Catalog write violates a database constraint"
        ) from error
    except ValueError as error:
        raise HTTPException(422, detail=str(error)) from error

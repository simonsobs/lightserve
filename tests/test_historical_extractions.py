"""Check the review and HTTP contract for historical extraction."""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from lightcurvedb.config import settings
from lightcurvedb.models.historical_extraction import HistoricalExtractionRun
from lightcurvedb.models.review import CandidateReviewDecision
from lightcurvedb.models.source import Source
from soauth.toolkit.fastapi import mock_global_setup

from lightserve.api import app as read_app
from lightserve.api.historical_extractions import historical_extractions_router
from lightserve.api.unassigned_sources import unassigned_sources_router
from lightserve.database import get_backend


def client_for(backend, grants=("lcs:review",)):
    app = mock_global_setup(FastAPI(), grants=list(grants))
    app.include_router(historical_extractions_router)
    app.include_router(unassigned_sources_router)
    app.dependency_overrides[get_backend] = lambda: backend
    return TestClient(app)


@pytest.fixture
def failed_run():
    now = datetime.now(UTC)
    return HistoricalExtractionRun(
        extraction_id=uuid4(),
        source_id=uuid4(),
        status="failed",
        created_at=now,
        updated_at=now,
        last_error="Map unavailable",
    )


def test_novel_review_returns_extraction_id(failed_run):
    decision = CandidateReviewDecision(
        source_id=failed_run.source_id,
        outcome="novel",
        historical_extraction_id=failed_run.extraction_id,
    )
    reviews = SimpleNamespace(decide=AsyncMock(return_value=decision))
    backend = SimpleNamespace(unassigned_sources=reviews)

    with client_for(backend) as client:
        response = client.post(
            "/unassigned/decision",
            json={
                "source_id": str(decision.source_id),
                "expected_version": 1,
                "outcome": "novel",
                "novel_name": "New transient",
                "reviewer": "test-reviewer",
                "queue_historical_extraction": True,
            },
        )

    assert response.status_code == 200
    assert response.json()["historical_extraction_id"] == str(failed_run.extraction_id)
    assert reviews.decide.await_args.args[0].queue_historical_extraction is True


def test_get_and_retry_failed_extraction(failed_run):
    queued = failed_run.model_copy(update={"status": "queued", "last_error": None})
    runs = SimpleNamespace(
        get_run=AsyncMock(return_value=failed_run),
        update_status=AsyncMock(return_value=queued),
    )
    url = f"/historical-extractions/{failed_run.extraction_id}"

    with client_for(SimpleNamespace(historical_extractions=runs)) as client:
        response = client.get(url)
        assert response.status_code == 200
        assert HistoricalExtractionRun.model_validate(response.json()) == failed_run

        response = client.post(f"{url}/retry")
        assert response.status_code == 202
        assert HistoricalExtractionRun.model_validate(response.json()) == queued

    runs.update_status.assert_awaited_once_with(failed_run, "queued")


@pytest.mark.parametrize("run_status", ["queued", "running", "completed", "failed"])
def test_retry_conflicts_for_active_completed_or_changed_runs(failed_run, run_status):
    run = failed_run.model_copy(update={"status": run_status})
    runs = SimpleNamespace(
        get_run=AsyncMock(return_value=run),
        update_status=AsyncMock(return_value=None),
    )
    url = f"/historical-extractions/{run.extraction_id}/retry"

    with client_for(SimpleNamespace(historical_extractions=runs)) as client:
        assert client.post(url).status_code == 409

    if run_status != "failed":
        runs.update_status.assert_not_awaited()


def test_unknown_extraction_and_review_permission():
    runs = SimpleNamespace(get_run=AsyncMock(return_value=None))
    backend = SimpleNamespace(historical_extractions=runs)
    url = f"/historical-extractions/{uuid4()}"

    with client_for(backend) as client:
        assert client.get(url).status_code == 404
        assert client.post(f"{url}/retry").status_code == 404

    runs.get_run.reset_mock()
    with client_for(backend, grants=("lcs:read",)) as client:
        assert client.get(url).status_code == 403
        assert client.post(f"{url}/retry").status_code == 403
    runs.get_run.assert_not_awaited()


def test_sqlite_rejects_extraction_and_keeps_candidate_review(monkeypatch):
    monkeypatch.setattr(settings, "backend_type", "sqlite")
    monkeypatch.setattr(settings, "sqlite_path", Path(":memory:"))
    now = datetime.now(UTC)
    source = Source(
        ra=15,
        dec=-30,
        first_seen=now,
        last_seen=now,
        status="unmatched",
        version=1,
    )
    command = {
        "source_id": str(source.source_id),
        "expected_version": 1,
        "outcome": "novel",
        "novel_name": "New transient",
        "reviewer": "test-reviewer",
    }

    with TestClient(read_app) as client:
        client.portal.call(read_app.database_backend.sources.create, source)
        rejected = client.post(
            "/unassigned/decision",
            json={**command, "queue_historical_extraction": True},
        )
        assert rejected.status_code == 501
        url = f"/historical-extractions/{uuid4()}"
        assert client.get(url).status_code == 501
        assert client.post(f"{url}/retry").status_code == 501

        review = client.post("/unassigned/decision", json=command)
        assert review.status_code == 200
        assert review.json() == {"source_id": str(source.source_id), "outcome": "novel"}

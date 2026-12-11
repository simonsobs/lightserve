"""Verify candidate reviews use the username from the signed SOAuth session."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from lightcurvedb.config import settings
from lightcurvedb.models.source import Source
from soauth.core.cryptography import generate_key_pair
from soauth.core.tokens import sign_payload
from soauth.core.user import UserData
from soauth.toolkit.fastapi import global_setup

from lightserve.api.unassigned_sources import unassigned_sources_router
from lightserve.database import lifespan

REVIEWER_USERNAME = "signed-in-reviewer"


@pytest.fixture
def review_session(monkeypatch):
    monkeypatch.setattr(settings, "backend_type", "sqlite")
    monkeypatch.setattr(settings, "sqlite_path", Path(":memory:"))
    app_id = uuid4()
    public_key, private_key = generate_key_pair("Ed25519", "test-key-password")
    app = global_setup(
        app=FastAPI(lifespan=lifespan),
        app_base_url="http://testserver",
        authentication_base_url="https://identity.example.test",
        app_id=app_id,
        client_secret="test-client-secret",
        public_key=public_key.decode(),
        key_pair_type="Ed25519",
    )
    app.include_router(unassigned_sources_router)
    user = UserData(
        user_id=uuid4(),
        user_name=REVIEWER_USERNAME,
        full_name="Signed In Reviewer",
        profile_image=None,
        email=None,
        grants={"lcs:review"},
        group_names=[],
        group_ids=[],
    )
    token = sign_payload(
        app_id=app_id,
        key_password="test-key-password",
        private_key=private_key,
        key_pair_type="Ed25519",
        payload={
            **user.model_dump(mode="json"),
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        },
    )

    with TestClient(app) as client:
        yield client, token


@pytest.mark.parametrize("legacy_payload", [{}, {"reviewer": "someone-else"}])
def test_candidate_review_attribution(review_session, legacy_payload):
    client, token = review_session
    now = datetime.now(UTC)
    source = Source(
        ra=15,
        dec=-30,
        first_seen=now,
        last_seen=now,
        status="unmatched",
        version=1,
    )
    target = source.model_copy(update={"source_id": uuid4()})
    for candidate in (source, target):
        client.portal.call(client.app.database_backend.sources.create, candidate)

    merge = {
        "source_id": str(source.source_id),
        "target_source_id": str(target.source_id),
        "expected_version": source.version,
        **legacy_payload,
    }
    client.cookies.set("profile_data", '{"username":"someone-else"}')
    assert client.post("/unassigned/merge", json=merge).status_code == 403

    client.cookies.set("access_token", token)
    response = client.post("/unassigned/merge", json=merge)
    assert response.is_success, response.text
    merged = client.get(f"/unassigned/{source.source_id}").json()
    assert merged["reviewed_by"] == REVIEWER_USERNAME

    candidate = client.get(f"/unassigned/{target.source_id}").json()
    response = client.post(
        "/unassigned/decision",
        json={
            "source_id": str(target.source_id),
            "expected_version": candidate["version"],
            "outcome": "noise",
            **legacy_payload,
        },
    )
    assert response.is_success, response.text
    reviewed = client.get(f"/unassigned/{target.source_id}").json()
    assert reviewed["reviewed_by"] == REVIEWER_USERNAME

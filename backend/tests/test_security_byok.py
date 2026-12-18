from __future__ import annotations

import logging
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.crypto import SecretCipher, SecretCipherError, credential_aad
from app.core.logging import SecretRedactionFilter
from app.core.trace import clear_trace_context, register_sensitive_secret, set_trace_id
from app.db.models import ModelCredential
from app.services.credential_tester import probe_credential_connectivity
from tests.conftest import register_and_get_headers


def test_auth_lifecycle_and_duplicate_email(client: TestClient) -> None:
    headers, user = register_and_get_headers(
        client, email="creator@example.com", username="director"
    )
    assert user["email"] == "creator@example.com"

    dup = client.post(
        "/api/v1/auth/register",
        json={"email": "CREATOR@example.com", "username": "dup", "password": "StrongPass123!"},
    )
    assert dup.status_code == 409

    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["id"] == user["id"]

    bad_login = client.post(
        "/api/v1/auth/login",
        json={"email": "creator@example.com", "password": "wrong-password"},
    )
    assert bad_login.status_code == 401

    good_login = client.post(
        "/api/v1/auth/login",
        json={"email": "creator@example.com", "password": "StrongPass123!"},
    )
    assert good_login.status_code == 200
    assert "access_token" in good_login.json()

    no_auth = client.get("/api/v1/auth/me")
    assert no_auth.status_code == 401


def test_byok_encryption_aad_binding_masking_and_log_redaction(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
) -> None:
    headers_a, user_a = register_and_get_headers(
        client, email="alice@example.com", username="alice"
    )
    headers_b, user_b = register_and_get_headers(client, email="bob@example.com", username="bob")

    raw_secret = "sk-super-secret-prod-key-9876543210"
    create_resp = client.post(
        "/api/v1/credentials",
        headers=headers_a,
        json={
            "name": "主文本模型",
            "provider": "mock",
            "capability": "text",
            "model_name": "mock-gpt-4o",
            "api_key": raw_secret,
            "is_default": True,
            "unit_price_config": {"input_per_1k": 0.005, "output_per_1k": 0.015},
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    cred_data = create_resp.json()
    assert raw_secret not in create_resp.text
    assert "encrypted_api_key" not in cred_data
    assert cred_data["key_mask"] == "sk-s****3210"

    # Verify database stores AES-256-GCM ciphertext and enforces user AAD binding
    with db_session_factory() as db:
        cred_row = db.scalar(
            select(ModelCredential).where(ModelCredential.id == uuid.UUID(cred_data["id"]))
        )
        assert cred_row is not None
        assert raw_secret not in cred_row.encrypted_api_key
        assert cred_row.encrypted_api_key.startswith("v1:")

        cipher = SecretCipher("dev-only-change-me-master-encryption-key-32bytes")
        assert (
            cipher.decrypt(cred_row.encrypted_api_key, aad=credential_aad(user_a["id"]))
            == raw_secret
        )
        with pytest.raises(SecretCipherError):
            cipher.decrypt(cred_row.encrypted_api_key, aad=credential_aad(user_b["id"]))

    # Verify cross-user isolation (IDOR protection)
    assert client.get("/api/v1/credentials", headers=headers_b).json() == []
    assert (
        client.post(f"/api/v1/credentials/{cred_data['id']}/test", headers=headers_b).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/v1/credentials/{cred_data['id']}",
            headers=headers_b,
            json={"name": "hijacked"},
        ).status_code
        == 404
    )
    assert (
        client.delete(f"/api/v1/credentials/{cred_data['id']}", headers=headers_b).status_code
        == 404
    )

    # Verify SecretRedactionFilter scrubs both regex patterns and registered secrets
    set_trace_id("tr_test_redaction")
    custom_token = "custom-byok-secret-token-xyz"
    register_sensitive_secret(custom_token)
    try:
        flt = SecretRedactionFilter()
        rec = logging.LogRecord(
            name="test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Headers: Authorization=Bearer abc1234567890 key=%s custom=%s",
            args=(raw_secret, custom_token),
            exc_info=None,
        )
        flt.filter(rec)
        rendered = rec.getMessage()
        assert raw_secret not in rendered
        assert custom_token not in rendered
        assert "abc1234567890" not in rendered
        assert "***REDACTED***" in rendered
    finally:
        clear_trace_context()


def test_credential_connectivity_mock_and_openai_compat(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
) -> None:
    headers, _ = register_and_get_headers(client, email="tester@example.com", username="tester")

    # 1. Mock valid credential
    ok_cred = client.post(
        "/api/v1/credentials",
        headers=headers,
        json={
            "name": "Mock Valid",
            "provider": "mock",
            "capability": "image",
            "model_name": "mock-flux-1",
            "api_key": "sk-mock-valid-key-0001",
        },
    ).json()

    trace_header = {"X-Trace-Id": "tr_connectivity_ok_01", **headers}
    ok_resp = client.post(f"/api/v1/credentials/{ok_cred['id']}/test", headers=trace_header)
    assert ok_resp.status_code == 200
    assert ok_resp.headers["X-Trace-Id"] == "tr_connectivity_ok_01"
    ok_body = ok_resp.json()
    assert ok_body["ok"] is True
    assert ok_body["status"] == "ok"
    assert ok_body["credential"]["last_test_status"] == "ok"

    # Verify ledger logged connectivity test with matching trace_id
    ledger = client.get(
        "/api/v1/ledger",
        headers=headers,
        params={"trace_id": "tr_connectivity_ok_01"},
    ).json()
    assert ledger["total_calls"] == 1
    assert ledger["items"][0]["trigger_source"] == "credential_test"
    assert ledger["items"][0]["status"] == "succeeded"

    # 2. Mock invalid credential
    bad_cred = client.post(
        "/api/v1/credentials",
        headers=headers,
        json={
            "name": "Mock Invalid",
            "provider": "mock",
            "capability": "video",
            "model_name": "mock-i2v",
            "api_key": "sk-mock-invalid-key-0002",
        },
    ).json()
    bad_resp = client.post(f"/api/v1/credentials/{bad_cred['id']}/test", headers=headers)
    assert bad_resp.status_code == 200
    assert bad_resp.json()["ok"] is False
    assert bad_resp.json()["error_code"] == "INVALID_API_KEY"
    assert bad_resp.json()["credential"]["last_test_status"] == "failed"

    # 3. OpenAI-compatible HTTP probe via MockTransport (200 and 401)
    oai_cred = client.post(
        "/api/v1/credentials",
        headers=headers,
        json={
            "name": "OpenAI Compat",
            "provider": "openai_compat",
            "capability": "text",
            "model_name": "gpt-4o-mini",
            "base_url": "https://api.example.test/v1",
            "api_key": "sk-openai-compat-real-key-8899",
        },
    ).json()

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.example.test/v1/models"
        assert request.headers["Authorization"] == "Bearer sk-openai-compat-real-key-8899"
        return httpx.Response(200, json={"data": [{"id": "gpt-4o-mini"}]})

    def _401_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "unauthorized"})

    with db_session_factory() as db:
        row = db.get(ModelCredential, uuid.UUID(oai_cred["id"]))
        assert row is not None
        with httpx.Client(transport=httpx.MockTransport(_ok_handler)) as mock_http:
            res_ok = probe_credential_connectivity(db, row, http_client=mock_http)
            assert res_ok.ok is True
            assert res_ok.status == "ok"

        with httpx.Client(transport=httpx.MockTransport(_401_handler)) as mock_http:
            res_401 = probe_credential_connectivity(db, row, http_client=mock_http)
            assert res_401.ok is False
            assert res_401.error_code == "INVALID_API_KEY"

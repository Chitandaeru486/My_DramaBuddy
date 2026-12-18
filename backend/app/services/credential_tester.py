from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from decimal import Decimal

import httpx
from sqlalchemy.orm import Session

from app.core.crypto import credential_aad, get_secret_cipher
from app.core.trace import get_trace_id, register_sensitive_secret
from app.db.base import utcnow
from app.db.models import ModelCredential, UsageLedger

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ConnectivityTestResult:
    ok: bool
    status: str
    error_code: str | None
    message: str
    latency_ms: int


def probe_credential_connectivity(
    db: Session,
    credential: ModelCredential,
    *,
    http_client: httpx.Client | None = None,
) -> ConnectivityTestResult:
    """Decrypt BYOK key in memory, run lightweight probe, update status, and record ledger."""
    cipher = get_secret_cipher()
    aad = credential_aad(str(credential.user_id))
    api_key = cipher.decrypt(credential.encrypted_api_key, aad=aad)
    register_sensitive_secret(api_key)

    started = time.perf_counter()
    ok = False
    error_code: str | None = None
    message = ""

    try:
        if credential.provider == "mock":
            lower_key = api_key.lower()
            if "invalid" in lower_key or "fail" in lower_key:
                ok = False
                error_code = "INVALID_API_KEY"
                message = "Mock 凭证测试失败：检测到测试用无效 Key。"
            else:
                ok = True
                message = f"Mock 连通性测试成功（model={credential.model_name}）。"
        elif credential.provider == "openai_compat":
            base_url = (credential.base_url or "https://api.openai.com/v1").rstrip("/")
            probe_url = f"{base_url}/models"
            headers = {"Authorization": f"Bearer {api_key}"}

            owns_client = http_client is None
            client = http_client or httpx.Client(timeout=10.0)
            try:
                resp = client.get(probe_url, headers=headers)
            finally:
                if owns_client:
                    client.close()

            if resp.status_code == 200:
                ok = True
                message = f"OpenAI 兼容接口连通成功（HTTP 200，model={credential.model_name}）。"
            elif resp.status_code in (401, 403):
                ok = False
                error_code = "INVALID_API_KEY"
                message = f"认证失败（HTTP {resp.status_code}），请检查 API Key 或权限。"
            elif resp.status_code == 429:
                ok = False
                error_code = "RATE_LIMITED"
                message = "上游返回 429 限流或额度不足，请检查账户配额。"
            elif resp.status_code >= 500:
                ok = False
                error_code = "UPSTREAM_5XX"
                message = f"上游服务端异常（HTTP {resp.status_code}）。"
            else:
                ok = False
                error_code = "PROVIDER_ERROR"
                message = f"上游返回异常状态码 HTTP {resp.status_code}。"
        else:
            ok = False
            error_code = "UNSUPPORTED_PROVIDER"
            message = f"一期暂未启用 provider={credential.provider} 的在线探测。"
    except httpx.TimeoutException:
        ok = False
        error_code = "UPSTREAM_TIMEOUT"
        message = "连通性探测超时（>10s），请检查 Base URL 或本地网络。"
    except httpx.HTTPError as exc:
        ok = False
        error_code = "NETWORK_TRANSIENT"
        message = f"网络请求失败：{type(exc).__name__}"

    latency_ms = max(1, int((time.perf_counter() - started) * 1000))
    status = "ok" if ok else "failed"

    credential.last_tested_at = utcnow()
    credential.last_test_status = status
    credential.last_test_message = message[:500]
    credential.last_test_latency_ms = latency_ms

    ledger = UsageLedger(
        trace_id=get_trace_id(),
        user_id=credential.user_id,
        credential_id=credential.id,
        trigger_source="credential_test",
        provider=credential.provider,
        model_name=credential.model_name,
        capability=credential.capability,
        input_tokens=0,
        output_tokens=0,
        media_units=Decimal("0.0000"),
        latency_ms=latency_ms,
        estimated_cost_usd=Decimal("0.000000"),
        status="succeeded" if ok else "failed",
        error_code=error_code,
    )
    db.add(ledger)
    db.commit()
    db.refresh(credential)

    logger.info(
        "Credential test finished: credential_id=%s provider=%s status=%s latency_ms=%d",
        credential.id,
        credential.provider,
        status,
        latency_ms,
    )
    return ConnectivityTestResult(
        ok=ok,
        status=status,
        error_code=error_code,
        message=message,
        latency_ms=latency_ms,
    )

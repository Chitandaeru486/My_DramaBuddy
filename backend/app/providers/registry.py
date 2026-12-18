from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import credential_aad, get_secret_cipher
from app.core.trace import register_sensitive_secret
from app.db.models import ModelCredential
from app.providers.base import ProviderAdapter, ProviderContext
from app.providers.errors import ProviderError
from app.providers.mock_provider import MockProviderAdapter
from app.providers.openai_compat import OpenAICompatProviderAdapter


def resolve_user_credential(
    db: Session,
    *,
    user_id: uuid.UUID,
    capability: str,
    credential_id: uuid.UUID | None = None,
) -> ModelCredential | None:
    """Resolve an active user credential strictly without cross-provider fallback."""
    if credential_id is not None:
        cred = db.scalar(
            select(ModelCredential).where(
                ModelCredential.id == credential_id,
                ModelCredential.user_id == user_id,
                ModelCredential.is_active.is_(True),
            )
        )
        if cred is None:
            raise ProviderError("INVALID_PARAMS", "指定的模型凭证不存在或已禁用。")
        return cred

    # Look for user's default credential for this capability
    cred = db.scalar(
        select(ModelCredential)
        .where(
            ModelCredential.user_id == user_id,
            ModelCredential.capability == capability,
            ModelCredential.is_active.is_(True),
        )
        .order_by(ModelCredential.is_default.desc(), ModelCredential.created_at.desc())
    )
    return cred


def build_provider_adapter(
    *,
    credential: ModelCredential | None,
    provider_override: str | None = None,
    model_override: str | None = None,
) -> ProviderAdapter:
    """Instantiate exact provider adapter. Never falls back to another provider."""
    if credential is None:
        provider = provider_override or "mock"
        if provider != "mock":
            raise ProviderError(
                "INVALID_API_KEY",
                f"未配置 {provider} 的 BYOK 模型凭证，请在凭证中心配置后重试。",
            )
        ctx = ProviderContext(
            provider="mock",
            model_name=model_override or "mock-default",
            api_key="sk-mock-built-in",
        )
        return MockProviderAdapter(ctx)

    cipher = get_secret_cipher()
    raw_key = cipher.decrypt(
        credential.encrypted_api_key,
        aad=credential_aad(str(credential.user_id)),
    )
    register_sensitive_secret(raw_key)
    ctx = ProviderContext(
        provider=credential.provider,
        model_name=credential.model_name,
        api_key=raw_key,
        base_url=credential.base_url,
        unit_price_config=dict(credential.unit_price_config or {}),
    )
    if credential.provider == "mock":
        return MockProviderAdapter(ctx)
    if credential.provider == "openai_compat":
        return OpenAICompatProviderAdapter(ctx)
    raise ProviderError(
        "UNSUPPORTED_CAPABILITY",
        f"暂未实现 provider={credential.provider} 的适配器，且系统严禁静默切换其他模型。",
    )

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.crypto import credential_aad, get_secret_cipher, mask_secret
from app.core.trace import register_sensitive_secret
from app.db.models import ModelCredential, User
from app.db.session import get_db
from app.schemas.credential import (
    CredentialCreateRequest,
    CredentialResponse,
    CredentialTestResponse,
    CredentialUpdateRequest,
)
from app.services.credential_tester import probe_credential_connectivity

router = APIRouter(prefix="/credentials", tags=["credentials"])


def _get_owned_credential(
    db: Session,
    user: User,
    credential_id: uuid.UUID,
) -> ModelCredential:
    cred = db.scalar(
        select(ModelCredential).where(
            ModelCredential.id == credential_id,
            ModelCredential.user_id == user.id,
        )
    )
    if cred is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="模型凭证不存在。")
    return cred


@router.post("", response_model=CredentialResponse, status_code=status.HTTP_201_CREATED)
def create_credential(
    payload: CredentialCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CredentialResponse:
    raw_key = payload.api_key.strip()
    register_sensitive_secret(raw_key)

    cipher = get_secret_cipher()
    encrypted = cipher.encrypt(raw_key, aad=credential_aad(str(current_user.id)))

    if payload.is_default:
        db.execute(
            update(ModelCredential)
            .where(
                ModelCredential.user_id == current_user.id,
                ModelCredential.capability == payload.capability,
            )
            .values(is_default=False)
        )

    cred = ModelCredential(
        user_id=current_user.id,
        name=payload.name.strip(),
        provider=payload.provider,
        capability=payload.capability,
        model_name=payload.model_name.strip(),
        base_url=payload.base_url.strip() if payload.base_url else None,
        encrypted_api_key=encrypted,
        key_mask=mask_secret(raw_key),
        is_default=payload.is_default,
        is_active=True,
        unit_price_config=payload.unit_price_config,
    )
    db.add(cred)
    db.commit()
    db.refresh(cred)
    return CredentialResponse.model_validate(cred)


@router.get("", response_model=list[CredentialResponse])
def list_credentials(
    capability: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[CredentialResponse]:
    stmt = select(ModelCredential).where(ModelCredential.user_id == current_user.id)
    if capability:
        stmt = stmt.where(ModelCredential.capability == capability)
    stmt = stmt.order_by(ModelCredential.created_at.desc())
    creds = db.scalars(stmt).all()
    return [CredentialResponse.model_validate(c) for c in creds]


@router.patch("/{credential_id}", response_model=CredentialResponse)
def update_credential(
    credential_id: uuid.UUID,
    payload: CredentialUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CredentialResponse:
    cred = _get_owned_credential(db, current_user, credential_id)

    if payload.name is not None:
        cred.name = payload.name.strip()
    if payload.model_name is not None:
        cred.model_name = payload.model_name.strip()
    if payload.base_url is not None:
        cred.base_url = payload.base_url.strip() or None
    if payload.is_active is not None:
        cred.is_active = payload.is_active
    if payload.unit_price_config is not None:
        cred.unit_price_config = payload.unit_price_config

    if payload.is_default is True:
        db.execute(
            update(ModelCredential)
            .where(
                ModelCredential.user_id == current_user.id,
                ModelCredential.capability == cred.capability,
                ModelCredential.id != cred.id,
            )
            .values(is_default=False)
        )
        cred.is_default = True
    elif payload.is_default is False:
        cred.is_default = False

    if payload.api_key is not None:
        raw_key = payload.api_key.strip()
        register_sensitive_secret(raw_key)
        cipher = get_secret_cipher()
        cred.encrypted_api_key = cipher.encrypt(raw_key, aad=credential_aad(str(current_user.id)))
        cred.key_mask = mask_secret(raw_key)
        cred.last_test_status = "untested"
        cred.last_test_message = None
        cred.last_test_latency_ms = None
        cred.last_tested_at = None

    db.commit()
    db.refresh(cred)
    return CredentialResponse.model_validate(cred)


@router.delete("/{credential_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_credential(
    credential_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    cred = _get_owned_credential(db, current_user, credential_id)
    db.delete(cred)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{credential_id}/test", response_model=CredentialTestResponse)
def test_credential(
    credential_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CredentialTestResponse:
    cred = _get_owned_credential(db, current_user, credential_id)
    result = probe_credential_connectivity(db, cred)
    return CredentialTestResponse(
        ok=result.ok,
        status=result.status,
        error_code=result.error_code,
        message=result.message,
        latency_ms=result.latency_ms,
        credential=CredentialResponse.model_validate(cred),
    )

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_storage
from app.db.models import ApprovalRequest, User
from app.db.session import get_db
from app.schemas.agent import ApprovalDecisionRequest, ApprovalResponse
from app.services.approval_service import decide_approval_request
from app.services.storage import StorageBackend

router = APIRouter(prefix="/approvals", tags=["hitl-approvals"])


def _get_owned_approval(
    db: Session,
    user: User,
    approval_id: uuid.UUID,
) -> ApprovalRequest:
    req = db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.id == approval_id,
            ApprovalRequest.user_id == user.id,
        )
    )
    if req is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="审批单不存在。")
    return req


@router.get("", response_model=list[ApprovalResponse])
def list_approvals(
    status_filter: str | None = Query(default=None, alias="status"),
    episode_id: uuid.UUID | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ApprovalResponse]:
    stmt = select(ApprovalRequest).where(ApprovalRequest.user_id == current_user.id)
    if status_filter:
        stmt = stmt.where(ApprovalRequest.status == status_filter)
    if episode_id:
        stmt = stmt.where(ApprovalRequest.episode_id == episode_id)
    items = db.scalars(stmt.order_by(ApprovalRequest.created_at.desc())).all()
    return [ApprovalResponse.model_validate(i) for i in items]


@router.get("/{approval_id}", response_model=ApprovalResponse)
def get_approval(
    approval_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ApprovalResponse:
    req = _get_owned_approval(db, current_user, approval_id)
    return ApprovalResponse.model_validate(req)


@router.post("/{approval_id}/decide", response_model=ApprovalResponse)
def decide_approval(
    approval_id: uuid.UUID,
    payload: ApprovalDecisionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    storage: StorageBackend = Depends(get_storage),
) -> ApprovalResponse:
    req = _get_owned_approval(db, current_user, approval_id)
    try:
        decided = decide_approval_request(
            db,
            user_id=current_user.id,
            approval=req,
            approve=payload.approve,
            decision_note=payload.decision_note,
            execute_inline=payload.execute_inline,
            storage=storage,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return ApprovalResponse.model_validate(decided)

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.models import AgentChangeProposal, Episode, User
from app.db.session import get_db
from app.schemas.agent import ProposalRejectRequest, ProposalResponse
from app.services.proposal_service import (
    ProposalConflictError,
    apply_change_proposal,
    reject_change_proposal,
)

router = APIRouter(tags=["agent-proposals"])


def _get_owned_proposal(
    db: Session,
    user: User,
    proposal_id: uuid.UUID,
) -> AgentChangeProposal:
    prop = db.scalar(
        select(AgentChangeProposal).where(
            AgentChangeProposal.id == proposal_id,
            AgentChangeProposal.user_id == user.id,
        )
    )
    if prop is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="变更提案不存在。")
    return prop


@router.get("/episodes/{episode_id}/proposals", response_model=list[ProposalResponse])
def list_episode_proposals(
    episode_id: uuid.UUID,
    status_filter: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ProposalResponse]:
    ep = db.scalar(
        select(Episode).where(
            Episode.id == episode_id,
            Episode.user_id == current_user.id,
            Episode.deleted_at.is_(None),
        )
    )
    if ep is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="单集不存在。")

    stmt = select(AgentChangeProposal).where(
        AgentChangeProposal.episode_id == ep.id,
        AgentChangeProposal.user_id == current_user.id,
    )
    if status_filter:
        stmt = stmt.where(AgentChangeProposal.status == status_filter)
    items = db.scalars(stmt.order_by(AgentChangeProposal.created_at.desc())).all()
    return [ProposalResponse.model_validate(i) for i in items]


@router.get("/proposals/{proposal_id}", response_model=ProposalResponse)
def get_proposal(
    proposal_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ProposalResponse:
    prop = _get_owned_proposal(db, current_user, proposal_id)
    return ProposalResponse.model_validate(prop)


@router.post("/proposals/{proposal_id}/apply", response_model=ProposalResponse)
def apply_proposal(
    proposal_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ProposalResponse:
    prop = _get_owned_proposal(db, current_user, proposal_id)
    try:
        applied = apply_change_proposal(db, user_id=current_user.id, proposal=prop)
    except ProposalConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "OPTIMISTIC_LOCK_CONFLICT",
                "message": str(exc),
                "conflicts": exc.conflicts,
            },
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return ProposalResponse.model_validate(applied)


@router.post("/proposals/{proposal_id}/reject", response_model=ProposalResponse)
def reject_proposal(
    proposal_id: uuid.UUID,
    payload: ProposalRejectRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ProposalResponse:
    prop = _get_owned_proposal(db, current_user, proposal_id)
    req = payload or ProposalRejectRequest()
    try:
        rejected = reject_change_proposal(db, proposal=prop, reason=req.reason)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return ProposalResponse.model_validate(rejected)

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.models import BudgetPolicy, User
from app.db.session import get_db
from app.schemas.ledger import BudgetPolicyResponse, BudgetPolicyUpdateRequest

router = APIRouter(prefix="/budget-policy", tags=["budget-policy"])


def _get_or_create_policy(db: Session, user: User) -> BudgetPolicy:
    policy = db.scalar(select(BudgetPolicy).where(BudgetPolicy.user_id == user.id))
    if policy is None:
        policy = BudgetPolicy(user_id=user.id)
        db.add(policy)
        db.commit()
        db.refresh(policy)
    return policy


@router.get("", response_model=BudgetPolicyResponse)
def get_budget_policy(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetPolicyResponse:
    policy = _get_or_create_policy(db, current_user)
    return BudgetPolicyResponse.model_validate(policy)


@router.put("", response_model=BudgetPolicyResponse)
def update_budget_policy(
    payload: BudgetPolicyUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetPolicyResponse:
    if payload.monthly_limit_usd < payload.daily_limit_usd:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="月度总预算上限不能小于每日预算上限。",
        )

    policy = _get_or_create_policy(db, current_user)
    policy.default_batch_limit_usd = payload.default_batch_limit_usd
    policy.daily_limit_usd = payload.daily_limit_usd
    policy.monthly_limit_usd = payload.monthly_limit_usd
    policy.currency = payload.currency.upper()
    db.commit()
    db.refresh(policy)
    return BudgetPolicyResponse.model_validate(policy)

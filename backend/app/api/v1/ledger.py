from __future__ import annotations

import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.models import UsageLedger, User
from app.db.session import get_db
from app.schemas.ledger import UsageLedgerItemResponse, UsageLedgerListResponse

router = APIRouter(prefix="/ledger", tags=["usage-ledger"])


@router.get("", response_model=UsageLedgerListResponse)
def list_usage_ledger(
    trace_id: str | None = None,
    series_id: uuid.UUID | None = None,
    episode_id: uuid.UUID | None = None,
    shot_id: uuid.UUID | None = None,
    provider: str | None = None,
    capability: str | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> UsageLedgerListResponse:
    stmt = select(UsageLedger).where(UsageLedger.user_id == current_user.id)
    if trace_id:
        stmt = stmt.where(UsageLedger.trace_id == trace_id.strip())
    if series_id:
        stmt = stmt.where(UsageLedger.series_id == series_id)
    if episode_id:
        stmt = stmt.where(UsageLedger.episode_id == episode_id)
    if shot_id:
        stmt = stmt.where(UsageLedger.shot_id == shot_id)
    if provider:
        stmt = stmt.where(UsageLedger.provider == provider.strip())
    if capability:
        stmt = stmt.where(UsageLedger.capability == capability.strip())
    if status_filter:
        stmt = stmt.where(UsageLedger.status == status_filter.strip())

    stmt = stmt.order_by(UsageLedger.created_at.desc()).limit(limit)
    rows = db.scalars(stmt).all()

    total_calls = len(rows)
    total_cost = sum((r.estimated_cost_usd for r in rows), Decimal("0.000000"))
    avg_latency = (
        round(sum(r.latency_ms for r in rows) / total_calls, 2) if total_calls > 0 else 0.0
    )

    return UsageLedgerListResponse(
        items=[UsageLedgerItemResponse.model_validate(r) for r in rows],
        total_calls=total_calls,
        total_estimated_cost_usd=total_cost,
        avg_latency_ms=avg_latency,
    )

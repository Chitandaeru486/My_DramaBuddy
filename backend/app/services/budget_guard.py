from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.db.models import AsyncTask, BatchRun, BudgetPolicy, ModelCredential, UsageLedger
from app.services.event_bus import EVENT_BUS

DEFAULT_TASK_UNIT_COSTS: dict[str, Decimal] = {
    "split_shots": Decimal("0.010000"),
    "gen_image": Decimal("0.040000"),
    "gen_video_i2v": Decimal("0.250000"),
    "gen_video_2_5d": Decimal("0.000000"),
    "gen_video_static": Decimal("0.000000"),
    "gen_tts": Decimal("0.015000"),
    "gen_bgm": Decimal("0.080000"),
    "render_mp4": Decimal("0.000000"),
}

_TASK_PRICE_KEY_MAP: dict[str, str] = {
    "split_shots": "per_split_call",
    "gen_image": "per_image",
    "gen_video_i2v": "per_video_clip",
    "gen_tts": "per_tts",
    "gen_bgm": "per_bgm",
}


@dataclass(frozen=True, slots=True)
class BudgetCheckResult:
    allowed: bool
    estimated_cost_usd: Decimal
    trigger_level: str | None = None  # batch_limit | daily_limit | monthly_limit
    current_spent_usd: Decimal = Decimal("0.000000")
    limit_usd: Decimal = Decimal("0.000000")
    shortfall_usd: Decimal = Decimal("0.000000")
    message: str = ""


def estimate_task_unit_cost(db: Session, task: AsyncTask) -> Decimal:
    """Estimate single-task cost strictly from credential unit pricing or capability defaults."""
    params = dict((task.input_payload or {}).get("params") or {})
    if "simulate_unit_cost_usd" in params:
        return Decimal(str(params["simulate_unit_cost_usd"])).quantize(Decimal("0.000001"))

    if task.credential_id is not None:
        cred = db.get(ModelCredential, task.credential_id)
        price_key = _TASK_PRICE_KEY_MAP.get(task.task_type)
        if cred is not None and price_key and price_key in (cred.unit_price_config or {}):
            return Decimal(str(cred.unit_price_config[price_key])).quantize(Decimal("0.000001"))

    return DEFAULT_TASK_UNIT_COSTS.get(task.task_type, Decimal("0.000000"))


def _get_or_create_budget_policy(db: Session, user_id: uuid.UUID) -> BudgetPolicy:
    policy = db.scalar(select(BudgetPolicy).where(BudgetPolicy.user_id == user_id))
    if policy is None:
        policy = BudgetPolicy(user_id=user_id)
        db.add(policy)
        db.flush()
    return policy


def _sum_user_ledger_since(db: Session, user_id: uuid.UUID, since: datetime) -> Decimal:
    total = db.scalar(
        select(func.coalesce(func.sum(UsageLedger.estimated_cost_usd), 0)).where(
            UsageLedger.user_id == user_id,
            UsageLedger.status == "succeeded",
            UsageLedger.created_at >= since,
        )
    )
    return Decimal(str(total or 0)).quantize(Decimal("0.000001"))


def check_two_tier_budget(
    db: Session,
    *,
    user_id: uuid.UUID,
    batch: BatchRun,
    estimated_cost_usd: Decimal,
) -> BudgetCheckResult:
    """Enforce Tier-1 (batch/episode) and Tier-2 (global daily/monthly) budget guardrails."""
    if estimated_cost_usd <= Decimal("0"):
        return BudgetCheckResult(allowed=True, estimated_cost_usd=Decimal("0.000000"))

    # Tier 1: Batch / episode run limit (+ any user-approved top-ups)
    batch_effective_limit = batch.budget_limit_usd + batch.budget_extra_approved_usd
    if batch.budget_spent_usd + estimated_cost_usd > batch_effective_limit:
        shortfall = (batch.budget_spent_usd + estimated_cost_usd) - batch_effective_limit
        return BudgetCheckResult(
            allowed=False,
            estimated_cost_usd=estimated_cost_usd,
            trigger_level="batch_limit",
            current_spent_usd=batch.budget_spent_usd,
            limit_usd=batch_effective_limit,
            shortfall_usd=shortfall.quantize(Decimal("0.000001")),
            message=(
                f"当前批次预算已达上限（已用 {batch.budget_spent_usd:.4f} / "
                f"上限 {batch_effective_limit:.4f} USD），是否追加额度继续？"
            ),
        )

    # Tier 2: Global daily and monthly limits
    policy = _get_or_create_budget_policy(db, user_id)
    now = utcnow()
    today_str = now.strftime("%Y-%m-%d")
    day_start = datetime(now.year, now.month, now.day, tzinfo=UTC)
    month_start = datetime(now.year, now.month, 1, tzinfo=UTC)

    daily_spent = _sum_user_ledger_since(db, user_id, day_start)
    daily_extra = (
        policy.daily_extra_approved_usd
        if policy.daily_extra_approved_date == today_str
        else Decimal("0.000000")
    )
    effective_daily_limit = policy.daily_limit_usd + daily_extra

    if daily_spent + estimated_cost_usd > effective_daily_limit:
        shortfall = (daily_spent + estimated_cost_usd) - effective_daily_limit
        return BudgetCheckResult(
            allowed=False,
            estimated_cost_usd=estimated_cost_usd,
            trigger_level="daily_limit",
            current_spent_usd=daily_spent,
            limit_usd=effective_daily_limit,
            shortfall_usd=shortfall.quantize(Decimal("0.000001")),
            message=(
                f"全局每日预算已达上限（今日已用 {daily_spent:.4f} / "
                f"上限 {effective_daily_limit:.4f} USD），是否追加今日额度继续？"
            ),
        )

    monthly_spent = _sum_user_ledger_since(db, user_id, month_start)
    if monthly_spent + estimated_cost_usd > policy.monthly_limit_usd:
        shortfall = (monthly_spent + estimated_cost_usd) - policy.monthly_limit_usd
        return BudgetCheckResult(
            allowed=False,
            estimated_cost_usd=estimated_cost_usd,
            trigger_level="monthly_limit",
            current_spent_usd=monthly_spent,
            limit_usd=policy.monthly_limit_usd,
            shortfall_usd=shortfall.quantize(Decimal("0.000001")),
            message=(
                f"全局月度预算已达上限（本月已用 {monthly_spent:.4f} / "
                f"上限 {policy.monthly_limit_usd:.4f} USD），是否追加月度额度继续？"
            ),
        )

    return BudgetCheckResult(allowed=True, estimated_cost_usd=estimated_cost_usd)


def pause_batch_for_budget_exceeded(
    db: Session,
    *,
    batch: BatchRun,
    triggering_task: AsyncTask,
    check: BudgetCheckResult,
) -> dict[str, Any]:
    """Gracefully pause current and queued sibling tasks while preserving all succeeded shots."""
    triggering_task.status = "PAUSED_BUDGET"
    triggering_task.attempt_count = max(0, triggering_task.attempt_count - 1)
    triggering_task.lease_owner = None
    triggering_task.lease_expires_at = None
    triggering_task.error_code = "BUDGET_EXCEEDED_PAUSED"
    triggering_task.error_message = check.message

    siblings = list(
        db.scalars(
            select(AsyncTask).where(
                AsyncTask.batch_run_id == batch.id,
                AsyncTask.id != triggering_task.id,
                AsyncTask.status.in_(("QUEUED", "RETRY_WAIT")),
            )
        ).all()
    )
    for sib in siblings:
        sib.status = "PAUSED_BUDGET"
        sib.error_code = "BUDGET_EXCEEDED_PAUSED"
        sib.error_message = check.message

    all_tasks = list(
        db.scalars(select(AsyncTask).where(AsyncTask.batch_run_id == batch.id)).all()
    )
    succeeded_count = sum(1 for t in all_tasks if t.status == "SUCCEEDED")
    paused_count = sum(1 for t in all_tasks if t.status == "PAUSED_BUDGET")

    pause_detail: dict[str, Any] = {
        "trigger_level": check.trigger_level,
        "current_spent_usd": str(check.current_spent_usd),
        "limit_usd": str(check.limit_usd),
        "next_task_cost_usd": str(check.estimated_cost_usd),
        "shortfall_usd": str(check.shortfall_usd),
        "succeeded_items": succeeded_count,
        "paused_items": paused_count,
        "message": check.message,
    }

    batch.status = "PAUSED_BUDGET_EXCEEDED"
    batch.succeeded_items = succeeded_count
    batch.pause_detail_json = pause_detail
    db.commit()
    db.refresh(batch)

    EVENT_BUS.publish(
        user_id=str(batch.user_id),
        episode_id=str(batch.episode_id),
        event_type="budget_exceeded_paused",
        payload={
            "batch_run_id": str(batch.id),
            "status": batch.status,
            **pause_detail,
        },
    )
    return pause_detail


def resume_paused_budget_batch(
    db: Session,
    *,
    batch: BatchRun,
    user_id: uuid.UUID,
    extra_batch_budget_usd: Decimal = Decimal("0.000000"),
    extra_daily_budget_usd: Decimal = Decimal("0.000000"),
    extra_monthly_budget_usd: Decimal = Decimal("0.000000"),
) -> tuple[BatchRun, list[uuid.UUID]]:
    """Apply user-approved budget top-up and re-queue ONLY PAUSED_BUDGET tasks."""
    if batch.status != "PAUSED_BUDGET_EXCEEDED":
        raise ValueError(
            f"当前批次状态为 {batch.status}，仅 PAUSED_BUDGET_EXCEEDED 支持追加额度续跑。"
        )

    if (
        extra_batch_budget_usd <= 0
        and extra_daily_budget_usd <= 0
        and extra_monthly_budget_usd <= 0
    ):
        raise ValueError("请至少追加一项正数预算额度（批次、每日或月度额度）。")

    if extra_batch_budget_usd > 0:
        batch.budget_extra_approved_usd += extra_batch_budget_usd

    if extra_daily_budget_usd > 0 or extra_monthly_budget_usd > 0:
        policy = _get_or_create_budget_policy(db, user_id)
        today_str = utcnow().strftime("%Y-%m-%d")
        if extra_daily_budget_usd > 0:
            if policy.daily_extra_approved_date != today_str:
                policy.daily_extra_approved_date = today_str
                policy.daily_extra_approved_usd = extra_daily_budget_usd
            else:
                policy.daily_extra_approved_usd += extra_daily_budget_usd
        if extra_monthly_budget_usd > 0:
            policy.monthly_limit_usd += extra_monthly_budget_usd

    paused_tasks = list(
        db.scalars(
            select(AsyncTask)
            .where(
                AsyncTask.batch_run_id == batch.id,
                AsyncTask.status == "PAUSED_BUDGET",
            )
            .order_by(AsyncTask.stage_order.asc(), AsyncTask.created_at.asc())
        ).all()
    )
    resumed_ids: list[uuid.UUID] = []
    for t in paused_tasks:
        t.status = "QUEUED"
        t.error_code = None
        t.error_message = None
        resumed_ids.append(t.id)

    batch.status = "RUNNING"
    batch.pause_detail_json = {}
    batch.finished_at = None
    db.commit()
    db.refresh(batch)

    EVENT_BUS.publish(
        user_id=str(batch.user_id),
        episode_id=str(batch.episode_id),
        event_type="batch_budget_resumed",
        payload={
            "batch_run_id": str(batch.id),
            "status": batch.status,
            "resumed_task_count": len(resumed_ids),
            "extra_batch_budget_usd": str(extra_batch_budget_usd),
            "extra_daily_budget_usd": str(extra_daily_budget_usd),
            "extra_monthly_budget_usd": str(extra_monthly_budget_usd),
        },
    )
    return batch, resumed_ids

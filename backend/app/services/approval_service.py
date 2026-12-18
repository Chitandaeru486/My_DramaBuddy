from __future__ import annotations

import uuid
from collections import deque
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.trace import get_trace_id
from app.db.base import utcnow
from app.db.models import (
    ApprovalRequest,
    Asset,
    AssetReference,
    Episode,
    GenerationCandidate,
    Shot,
)
from app.services.event_bus import EVENT_BUS
from app.services.policy_engine import PolicyAssessment
from app.services.storage import StorageBackend, get_storage_backend
from app.services.task_engine import create_batch_run, execute_async_task_step
from app.workers.tasks import dispatch_task_ids


def create_approval_request(
    db: Session,
    *,
    user_id: uuid.UUID,
    assessment: PolicyAssessment,
    action_payload: dict[str, Any],
    episode_id: uuid.UUID | None = None,
    thread_id: uuid.UUID | None = None,
) -> ApprovalRequest:
    req = ApprovalRequest(
        user_id=user_id,
        trace_id=get_trace_id(),
        thread_id=thread_id,
        episode_id=episode_id,
        action_type=assessment.action_type,
        risk_level=assessment.risk_level,
        title=assessment.title[:200],
        summary=assessment.summary,
        impact_summary_json=assessment.impact_summary,
        estimated_cost_usd=assessment.estimated_cost_usd,
        action_payload_json=action_payload,
        status="PENDING",
    )
    db.add(req)
    db.commit()
    db.refresh(req)

    if episode_id is not None:
        EVENT_BUS.publish(
            user_id=str(user_id),
            episode_id=str(episode_id),
            event_type="approval_requested",
            payload={
                "approval_id": str(req.id),
                "action_type": req.action_type,
                "title": req.title,
                "estimated_cost_usd": str(req.estimated_cost_usd),
                "impact_summary": req.impact_summary_json,
            },
        )
    return req


def _drain_inline(
    db: Session,
    queued_ids: list[uuid.UUID],
    storage: StorageBackend,
) -> None:
    bind = db.get_bind()
    factory = sessionmaker(bind=bind, autoflush=False, autocommit=False, expire_on_commit=False)
    queue: deque[uuid.UUID] = deque(queued_ids)
    steps = 0
    while queue and steps < 200:
        steps += 1
        tid = queue.popleft()
        out = execute_async_task_step(
            session_factory=factory,
            task_id=tid,
            worker_id="approval-inline-worker",
            storage=storage,
        )
        if out.requeue_delay_sec is not None:
            queue.append(tid)
        for nxt in out.next_task_ids:
            queue.append(nxt)


def decide_approval_request(
    db: Session,
    *,
    user_id: uuid.UUID,
    approval: ApprovalRequest,
    approve: bool,
    decision_note: str = "",
    execute_inline: bool = False,
    storage: StorageBackend | None = None,
) -> ApprovalRequest:
    """Approve & execute or reject a PENDING L2 HITL approval request."""
    if approval.status != "PENDING":
        raise ValueError(f"审批单当前状态为 {approval.status}，无法重复审批。")

    active_storage = storage or get_storage_backend()
    approval.decision_note = decision_note[:300] if decision_note else None
    approval.decided_at = utcnow()

    if not approve:
        approval.status = "REJECTED"
        db.commit()
        db.refresh(approval)
        if approval.episode_id:
            EVENT_BUS.publish(
                user_id=str(user_id),
                episode_id=str(approval.episode_id),
                event_type="approval_decided",
                payload={"approval_id": str(approval.id), "status": "REJECTED"},
            )
        return approval

    approval.status = "APPROVED"
    db.commit()

    payload = dict(approval.action_payload_json or {})
    try:
        if approval.action_type in (
            "batch_gen_images",
            "batch_gen_videos",
            "batch_gen_audio",
            "batch_gen_bgm",
            "full_auto_pipeline",
        ):
            ep_id = uuid.UUID(str(payload["episode_id"]))
            episode = db.scalar(
                select(Episode).where(
                    Episode.id == ep_id,
                    Episode.user_id == user_id,
                    Episode.deleted_at.is_(None),
                )
            )
            if episode is None:
                raise ValueError("审批关联的目标单集已不存在。")

            raw_shot_ids = payload.get("shot_ids")
            shot_uuids = [uuid.UUID(str(s)) for s in raw_shot_ids] if raw_shot_ids else None
            batch, queued_ids = create_batch_run(
                db,
                user_id=user_id,
                episode=episode,
                run_type=str(payload["run_type"]),
                shot_ids=shot_uuids,
                credential_map=payload.get("credential_map"),
                params=payload.get("params"),
                shot_params_override=payload.get("shot_params_override"),
            )
            if queued_ids:
                if execute_inline:
                    _drain_inline(db, queued_ids, active_storage)
                    db.expire_all()
                    approval = db.get(ApprovalRequest, approval.id) or approval
                    batch_refreshed = db.get(type(batch), batch.id)
                    batch_status = batch_refreshed.status if batch_refreshed else batch.status
                else:
                    dispatch_task_ids(queued_ids)
                    batch_status = batch.status
            else:
                batch_status = batch.status

            approval.status = "EXECUTED"
            approval.executed_result_json = {
                "batch_run_id": str(batch.id),
                "batch_status": batch_status,
                "queued_tasks": len(queued_ids),
            }

        elif approval.action_type == "delete_referenced_asset":
            asset_id = uuid.UUID(str(payload["asset_id"]))
            asset = db.scalar(
                select(Asset).where(
                    Asset.id == asset_id,
                    Asset.user_id == user_id,
                    Asset.deleted_at.is_(None),
                )
            )
            if asset is None:
                raise ValueError("目标资产不存在或已删除。")
            refs = list(
                db.scalars(
                    select(AssetReference).where(
                        AssetReference.asset_id == asset.id,
                        AssetReference.user_id == user_id,
                    )
                ).all()
            )
            for ref in refs:
                db.delete(ref)
            asset.deleted_at = utcnow()
            approval.status = "EXECUTED"
            approval.executed_result_json = {
                "deleted_asset_id": str(asset.id),
                "removed_references": len(refs),
            }

        elif approval.action_type == "hard_delete_candidates":
            cand_ids = [uuid.UUID(str(c)) for c in payload.get("candidate_ids") or []]
            cands = list(
                db.scalars(
                    select(GenerationCandidate).where(
                        GenerationCandidate.id.in_(cand_ids),
                        GenerationCandidate.user_id == user_id,
                    )
                ).all()
            )
            removed = 0
            for cand in cands:
                if cand.shot_id is not None:
                    shot = db.get(Shot, cand.shot_id)
                    if shot is not None and shot.user_id == user_id:
                        if shot.selected_image_candidate_id == cand.id:
                            shot.selected_image_candidate_id = None
                        if shot.selected_video_candidate_id == cand.id:
                            shot.selected_video_candidate_id = None
                        if shot.selected_tts_candidate_id == cand.id:
                            shot.selected_tts_candidate_id = None
                if cand.storage_key:
                    active_storage.delete(cand.storage_key)
                db.delete(cand)
                removed += 1
            approval.status = "EXECUTED"
            approval.executed_result_json = {"hard_deleted_candidates": removed}
        else:
            raise ValueError(f"暂不支持自动执行审批类型: {approval.action_type}")

    except Exception as exc:
        approval.status = "FAILED"
        approval.executed_result_json = {"error": str(exc)}

    db.commit()
    db.refresh(approval)

    if approval.episode_id:
        EVENT_BUS.publish(
            user_id=str(user_id),
            episode_id=str(approval.episode_id),
            event_type="approval_decided",
            payload={
                "approval_id": str(approval.id),
                "status": approval.status,
                "executed_result": approval.executed_result_json,
            },
        )
    return approval

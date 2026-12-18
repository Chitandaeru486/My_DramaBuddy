from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.trace import get_trace_id
from app.db.base import utcnow
from app.db.models import AgentChangeProposal, DraftRevision, Episode, Shot
from app.services.event_bus import EVENT_BUS

ALLOWED_SHOT_DIFF_FIELDS: frozenset[str] = frozenset(
    {
        "title",
        "narration_or_dialogue",
        "emotion",
        "visual_prompt",
        "camera_movement",
        "motion_mode",
        "duration_sec",
    }
)

ALLOWED_EPISODE_DIFF_FIELDS: frozenset[str] = frozenset(
    {
        "title",
        "script_content",
        "recap_summary",
        "character_state_snapshot",
    }
)


class ProposalConflictError(RuntimeError):
    """Raised when live entities changed since the Diff proposal was created."""

    def __init__(self, message: str, conflicts: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.conflicts = conflicts


def _shot_snapshot(shot: Shot) -> dict[str, Any]:
    return {
        "order_index": shot.order_index,
        "title": shot.title,
        "narration_or_dialogue": shot.narration_or_dialogue,
        "speaker_asset_id": str(shot.speaker_asset_id) if shot.speaker_asset_id else None,
        "emotion": shot.emotion,
        "visual_prompt": shot.visual_prompt,
        "camera_movement": shot.camera_movement,
        "motion_mode": shot.motion_mode,
        "duration_sec": shot.duration_sec,
        "bgm_asset_id": str(shot.bgm_asset_id) if shot.bgm_asset_id else None,
    }


def _episode_snapshot(episode: Episode) -> dict[str, Any]:
    return {
        "title": episode.title,
        "script_content": episode.script_content,
        "workflow_mode": episode.workflow_mode,
        "recap_summary": episode.recap_summary,
        "character_state_snapshot": episode.character_state_snapshot,
        "status": episode.status,
    }


def create_shots_diff_proposal(
    db: Session,
    *,
    user_id: uuid.UUID,
    episode: Episode,
    summary: str,
    shot_updates: list[dict[str, Any]],
    thread_id: uuid.UUID | None = None,
) -> AgentChangeProposal:
    """Create a structured Before/After Diff proposal for shots WITHOUT mutating live shots."""
    if not shot_updates:
        raise ValueError("变更提案至少需要包含一条分镜修改。")

    base_versions: dict[str, int] = {}
    diff_items: list[dict[str, Any]] = []
    has_user_edited = False

    for upd in shot_updates:
        raw_shot_id = upd.get("shot_id")
        if not raw_shot_id:
            raise ValueError("每条分镜变更必须指定 shot_id。")
        shot_uuid = uuid.UUID(str(raw_shot_id))
        shot = db.scalar(
            select(Shot).where(
                Shot.id == shot_uuid,
                Shot.episode_id == episode.id,
                Shot.user_id == user_id,
                Shot.deleted_at.is_(None),
            )
        )
        if shot is None:
            raise ValueError(f"目标分镜不存在或不属于本集: {raw_shot_id}")

        field_diffs: list[dict[str, Any]] = []
        changes = dict(upd.get("changes") or {})
        for field_name, new_val in changes.items():
            if field_name not in ALLOWED_SHOT_DIFF_FIELDS:
                continue
            old_val = getattr(shot, field_name)
            if old_val != new_val:
                field_diffs.append(
                    {"field": field_name, "before": old_val, "after": new_val}
                )

        if not field_diffs:
            continue

        if shot.is_user_edited:
            has_user_edited = True
        base_versions[str(shot.id)] = shot.version
        diff_items.append(
            {
                "target_type": "shot",
                "target_id": str(shot.id),
                "order_index": shot.order_index,
                "label": f"第 {shot.order_index} 镜 · {shot.title or '未命名'}",
                "base_version": shot.version,
                "is_user_edited": shot.is_user_edited,
                "fields": field_diffs,
            }
        )

    if not diff_items:
        raise ValueError("未检测到任何实际字段差异，无需生成变更提案。")

    proposal = AgentChangeProposal(
        thread_id=thread_id,
        user_id=user_id,
        episode_id=episode.id,
        trace_id=get_trace_id(),
        summary=summary[:300],
        target_scope="shots_batch",
        base_versions_json=base_versions,
        diff_payload_json=diff_items,
        has_user_edited_overwrite=has_user_edited,
        status="PENDING",
    )
    db.add(proposal)
    db.commit()
    db.refresh(proposal)

    EVENT_BUS.publish(
        user_id=str(user_id),
        episode_id=str(episode.id),
        event_type="proposal_created",
        payload={
            "proposal_id": str(proposal.id),
            "summary": proposal.summary,
            "target_scope": proposal.target_scope,
            "change_count": len(diff_items),
            "has_user_edited_overwrite": has_user_edited,
        },
    )
    return proposal


def create_new_shots_proposal(
    db: Session,
    *,
    user_id: uuid.UUID,
    episode: Episode,
    summary: str,
    new_shots: list[dict[str, Any]],
    thread_id: uuid.UUID | None = None,
) -> AgentChangeProposal:
    """Create an L1 Diff proposal to add brand-new shots without mutating live shots yet."""
    if not new_shots:
        raise ValueError("新增分镜提案至少需要包含 1 个镜头。")

    existing = list(
        db.scalars(
            select(Shot)
            .where(
                Shot.episode_id == episode.id,
                Shot.user_id == user_id,
                Shot.deleted_at.is_(None),
            )
            .order_by(Shot.order_index.asc())
        ).all()
    )
    next_order = (existing[-1].order_index + 1) if existing else 1
    diff_items: list[dict[str, Any]] = []

    for idx, item in enumerate(new_shots):
        order_idx = int(item.get("order_index") or (next_order + idx))
        title = str(item.get("title") or f"第 {order_idx} 镜")[:200]
        dialogue = str(item.get("narration_or_dialogue") or "")
        visual_prompt = str(item.get("visual_prompt") or "")
        emotion = str(item.get("emotion") or "dramatic")[:60]
        camera_movement = str(item.get("camera_movement") or "zoom_in")[:120]
        motion_mode = str(item.get("motion_mode") or "ken_burns_2_5d")
        if motion_mode not in ("static", "ken_burns_2_5d", "i2v"):
            motion_mode = "ken_burns_2_5d"
        duration_sec = float(item.get("duration_sec") or 3.5)
        duration_sec = max(1.0, min(duration_sec, 15.0))

        diff_items.append(
            {
                "target_type": "new_shot",
                "target_id": f"new_shot_{idx + 1}",
                "order_index": order_idx,
                "label": f"[新增] 第 {order_idx} 镜 · {title}",
                "base_version": episode.version,
                "is_user_edited": False,
                "fields": [
                    {"field": "title", "before": "(新增镜头)", "after": title},
                    {"field": "narration_or_dialogue", "before": "", "after": dialogue},
                    {"field": "visual_prompt", "before": "", "after": visual_prompt},
                    {"field": "emotion", "before": "", "after": emotion},
                    {"field": "camera_movement", "before": "", "after": camera_movement},
                    {"field": "motion_mode", "before": "", "after": motion_mode},
                    {"field": "duration_sec", "before": 0, "after": duration_sec},
                ],
            }
        )

    proposal = AgentChangeProposal(
        thread_id=thread_id,
        user_id=user_id,
        episode_id=episode.id,
        trace_id=get_trace_id(),
        summary=summary[:300],
        target_scope="shots_create",
        base_versions_json={f"episode:{episode.id}": episode.version},
        diff_payload_json=diff_items,
        has_user_edited_overwrite=False,
        status="PENDING",
    )
    db.add(proposal)
    db.commit()
    db.refresh(proposal)

    EVENT_BUS.publish(
        user_id=str(user_id),
        episode_id=str(episode.id),
        event_type="proposal_created",
        payload={
            "proposal_id": str(proposal.id),
            "summary": proposal.summary,
            "target_scope": proposal.target_scope,
            "change_count": len(diff_items),
            "has_user_edited_overwrite": False,
        },
    )
    return proposal


def create_episode_script_diff_proposal(
    db: Session,
    *,
    user_id: uuid.UUID,
    episode: Episode,
    summary: str,
    changes: dict[str, Any],
    thread_id: uuid.UUID | None = None,
) -> AgentChangeProposal:
    """Create a structured Before/After Diff proposal for episode script/memory."""
    field_diffs: list[dict[str, Any]] = []
    for field_name, new_val in changes.items():
        if field_name not in ALLOWED_EPISODE_DIFF_FIELDS:
            continue
        old_val = getattr(episode, field_name)
        if old_val != new_val:
            field_diffs.append({"field": field_name, "before": old_val, "after": new_val})

    if not field_diffs:
        raise ValueError("未检测到剧本或连载记忆差异，无需生成提案。")

    proposal = AgentChangeProposal(
        thread_id=thread_id,
        user_id=user_id,
        episode_id=episode.id,
        trace_id=get_trace_id(),
        summary=summary[:300],
        target_scope="episode_script",
        base_versions_json={str(episode.id): episode.version},
        diff_payload_json=[
            {
                "target_type": "episode",
                "target_id": str(episode.id),
                "label": f"第 {episode.episode_number} 集 · {episode.title}",
                "base_version": episode.version,
                "is_user_edited": True,
                "fields": field_diffs,
            }
        ],
        has_user_edited_overwrite=True,
        status="PENDING",
    )
    db.add(proposal)
    db.commit()
    db.refresh(proposal)

    EVENT_BUS.publish(
        user_id=str(user_id),
        episode_id=str(episode.id),
        event_type="proposal_created",
        payload={
            "proposal_id": str(proposal.id),
            "summary": proposal.summary,
            "target_scope": proposal.target_scope,
            "change_count": 1,
        },
    )
    return proposal


def apply_change_proposal(
    db: Session,
    *,
    user_id: uuid.UUID,
    proposal: AgentChangeProposal,
) -> AgentChangeProposal:
    """Atomically apply a PENDING Diff proposal with optimistic-lock verification."""
    if proposal.status != "PENDING":
        raise ValueError(f"当前提案状态为 {proposal.status}，无法重复应用。")

    conflicts: list[dict[str, Any]] = []
    loaded_targets: list[tuple[dict[str, Any], Shot | Episode | None]] = []

    for item in proposal.diff_payload_json:
        target_type = item["target_type"]
        if target_type == "new_shot":
            loaded_targets.append((item, None))
            continue

        target_id = uuid.UUID(str(item["target_id"]))
        expected_v = int(proposal.base_versions_json.get(str(target_id), item["base_version"]))

        if target_type == "shot":
            target = db.scalar(
                select(Shot).where(
                    Shot.id == target_id,
                    Shot.user_id == user_id,
                    Shot.deleted_at.is_(None),
                )
            )
            if target is None:
                conflicts.append(
                    {"target_id": str(target_id), "reason": "TARGET_DELETED"}
                )
                continue
            if target.version != expected_v:
                conflicts.append(
                    {
                        "target_id": str(target_id),
                        "expected_version": expected_v,
                        "current_version": target.version,
                        "reason": "VERSION_MISMATCH",
                    }
                )
                continue
            loaded_targets.append((item, target))
        elif target_type == "episode":
            target = db.scalar(
                select(Episode).where(
                    Episode.id == target_id,
                    Episode.user_id == user_id,
                    Episode.deleted_at.is_(None),
                )
            )
            if target is None:
                conflicts.append(
                    {"target_id": str(target_id), "reason": "TARGET_DELETED"}
                )
                continue
            if target.version != expected_v:
                conflicts.append(
                    {
                        "target_id": str(target_id),
                        "expected_version": expected_v,
                        "current_version": target.version,
                        "reason": "VERSION_MISMATCH",
                    }
                )
                continue
            loaded_targets.append((item, target))

    if conflicts:
        proposal.status = "CONFLICT"
        db.commit()
        raise ProposalConflictError(
            "目标分镜/剧集在生成提案后已被修改，发生乐观锁冲突，请重新生成提案。",
            conflicts=conflicts,
        )

    trace_id = get_trace_id()
    for item, target in loaded_targets:
        if target is None and item.get("target_type") == "new_shot":
            field_map = {f["field"]: f["after"] for f in item.get("fields") or []}
            new_shot = Shot(
                episode_id=proposal.episode_id,
                user_id=user_id,
                order_index=int(item.get("order_index") or 1),
                title=str(field_map.get("title") or "新分镜")[:200],
                narration_or_dialogue=str(field_map.get("narration_or_dialogue") or ""),
                emotion=str(field_map.get("emotion") or "dramatic")[:60],
                visual_prompt=str(field_map.get("visual_prompt") or ""),
                camera_movement=str(field_map.get("camera_movement") or "zoom_in")[:120],
                motion_mode=str(field_map.get("motion_mode") or "ken_burns_2_5d"),
                duration_sec=float(field_map.get("duration_sec") or 3.5),
                is_user_edited=False,
                version=1,
            )
            db.add(new_shot)
            db.flush()
            db.add(
                DraftRevision(
                    user_id=user_id,
                    target_type="shot",
                    target_id=new_shot.id,
                    version_number=1,
                    snapshot_json=_shot_snapshot(new_shot),
                    change_summary=f"应用 Agent 新增分镜提案：{proposal.summary}",
                    change_source="agent_proposal",
                    trace_id=trace_id,
                )
            )
        elif isinstance(target, Shot):
            for f in item["fields"]:
                if f["field"] in ALLOWED_SHOT_DIFF_FIELDS:
                    setattr(target, f["field"], f["after"])
            target.version += 1
            db.add(
                DraftRevision(
                    user_id=user_id,
                    target_type="shot",
                    target_id=target.id,
                    version_number=target.version,
                    snapshot_json=_shot_snapshot(target),
                    change_summary=f"应用 Agent 提案：{proposal.summary}",
                    change_source="agent_proposal",
                    trace_id=trace_id,
                )
            )
        else:
            for f in item["fields"]:
                if f["field"] in ALLOWED_EPISODE_DIFF_FIELDS:
                    setattr(target, f["field"], f["after"])
            target.version += 1
            db.add(
                DraftRevision(
                    user_id=user_id,
                    target_type="episode",
                    target_id=target.id,
                    version_number=target.version,
                    snapshot_json=_episode_snapshot(target),
                    change_summary=f"应用 Agent 提案：{proposal.summary}",
                    change_source="agent_proposal",
                    trace_id=trace_id,
                )
            )

    proposal.status = "APPLIED"
    proposal.applied_at = utcnow()
    db.commit()
    db.refresh(proposal)

    EVENT_BUS.publish(
        user_id=str(user_id),
        episode_id=str(proposal.episode_id),
        event_type="proposal_applied",
        payload={
            "proposal_id": str(proposal.id),
            "status": proposal.status,
            "applied_count": len(loaded_targets),
        },
    )
    return proposal


def reject_change_proposal(
    db: Session,
    *,
    proposal: AgentChangeProposal,
    reason: str = "",
) -> AgentChangeProposal:
    if proposal.status != "PENDING":
        raise ValueError(f"当前提案状态为 {proposal.status}，无法拒绝。")
    proposal.status = "REJECTED"
    proposal.rejected_at = utcnow()
    proposal.rejection_reason = reason[:300] if reason else None
    db.commit()
    db.refresh(proposal)
    return proposal

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Asset, AssetReference, Episode, GenerationCandidate, Shot
from app.services.budget_guard import DEFAULT_TASK_UNIT_COSTS

L0_READ_ACTIONS: frozenset[str] = frozenset(
    {
        "get_episode_overview",
        "list_episode_shots",
        "get_continuity_context",
        "get_usage_summary",
    }
)

L1_PROPOSAL_ACTIONS: frozenset[str] = frozenset(
    {
        "propose_shots_diff",
        "propose_episode_script_diff",
    }
)

L2_APPROVAL_ACTIONS: frozenset[str] = frozenset(
    {
        "batch_gen_images",
        "batch_gen_videos",
        "batch_gen_audio",
        "batch_gen_bgm",
        "full_auto_pipeline",
        "delete_referenced_asset",
        "hard_delete_candidates",
        "overwrite_user_edited_shots",
    }
)

RUN_TYPE_TO_ACTION_TYPE: dict[str, str] = {
    "gen_images": "batch_gen_images",
    "gen_videos": "batch_gen_videos",
    "gen_audio": "batch_gen_audio",
    "gen_bgm": "batch_gen_bgm",
    "full_auto_pipeline": "full_auto_pipeline",
}


@dataclass(frozen=True, slots=True)
class PolicyAssessment:
    action_type: str
    risk_level: str  # L0 | L1 | L2
    requires_approval: bool
    title: str
    summary: str
    estimated_cost_usd: Decimal
    impact_summary: dict[str, Any]


def assess_batch_generation_action(
    db: Session,
    *,
    user_id: uuid.UUID,
    episode: Episode,
    run_type: str,
    shot_ids: list[uuid.UUID] | None = None,
) -> PolicyAssessment:
    """Estimate cost and impact scope for high-cost multimodal batch generation (L2)."""
    stmt = select(Shot).where(
        Shot.episode_id == episode.id,
        Shot.user_id == user_id,
        Shot.deleted_at.is_(None),
    )
    if shot_ids:
        stmt = stmt.where(Shot.id.in_(shot_ids))
    shots = list(db.scalars(stmt.order_by(Shot.order_index.asc())).all())
    shot_count = len(shots)

    action_type = RUN_TYPE_TO_ACTION_TYPE.get(run_type, "full_auto_pipeline")
    i2v_count = sum(1 for s in shots if s.motion_mode == "i2v")
    k25d_count = sum(1 for s in shots if s.motion_mode == "ken_burns_2_5d")
    static_count = sum(1 for s in shots if s.motion_mode == "static")

    if run_type == "gen_images":
        est = DEFAULT_TASK_UNIT_COSTS["gen_image"] * shot_count
        title = f"审批：批量生成分镜图（{shot_count} 镜）"
    elif run_type == "gen_videos":
        est = DEFAULT_TASK_UNIT_COSTS["gen_video_i2v"] * i2v_count
        title = f"审批：批量生成动态视频（I2V {i2v_count} 镜 / 2.5D {k25d_count} 镜）"
    elif run_type == "gen_audio":
        est = DEFAULT_TASK_UNIT_COSTS["gen_tts"] * shot_count
        title = f"审批：批量生成角色配音 TTS（{shot_count} 镜）"
    elif run_type == "gen_bgm":
        est = DEFAULT_TASK_UNIT_COSTS["gen_bgm"]
        title = "审批：AI 生成本集背景音乐 BGM"
    else:
        effective_shots = max(shot_count, 3)
        est = (
            DEFAULT_TASK_UNIT_COSTS["split_shots"]
            + DEFAULT_TASK_UNIT_COSTS["gen_image"] * effective_shots
            + DEFAULT_TASK_UNIT_COSTS["gen_video_i2v"] * i2v_count
            + DEFAULT_TASK_UNIT_COSTS["gen_tts"] * effective_shots
        )
        title = f"审批：启动全自动一条龙整集流水线（{episode.title}）"

    summary = (
        f"即将对《{episode.title}》执行 {run_type}，涉及 {shot_count} 个分镜"
        f"（I2V={i2v_count}, 2.5D={k25d_count}, 静态={static_count}），"
        f"预估消耗约 {est:.4f} USD。"
    )
    return PolicyAssessment(
        action_type=action_type,
        risk_level="L2",
        requires_approval=True,
        title=title,
        summary=summary,
        estimated_cost_usd=est.quantize(Decimal("0.000001")),
        impact_summary={
            "episode_id": str(episode.id),
            "episode_title": episode.title,
            "run_type": run_type,
            "shot_count": shot_count,
            "i2v_shots": i2v_count,
            "ken_burns_shots": k25d_count,
            "static_shots": static_count,
        },
    )


def assess_delete_asset_action(
    db: Session,
    *,
    user_id: uuid.UUID,
    asset: Asset,
) -> PolicyAssessment:
    refs = list(
        db.scalars(
            select(AssetReference).where(
                AssetReference.asset_id == asset.id,
                AssetReference.user_id == user_id,
            )
        ).all()
    )
    ref_count = len(refs)
    return PolicyAssessment(
        action_type="delete_referenced_asset",
        risk_level="L2",
        requires_approval=True,
        title=f"审批：删除跨项目资产《{asset.name}》（被引用 {ref_count} 处）",
        summary=(
            f"资产《{asset.name}》（类型 {asset.asset_type}）当前存在 {ref_count} 条剧集/分镜引用，"
            "删除将清理这些引用关系，需人工审批确认。"
        ),
        estimated_cost_usd=Decimal("0.000000"),
        impact_summary={
            "asset_id": str(asset.id),
            "asset_name": asset.name,
            "asset_type": asset.asset_type,
            "reference_count": ref_count,
            "references": [
                {
                    "series_id": str(r.series_id) if r.series_id else None,
                    "episode_id": str(r.episode_id) if r.episode_id else None,
                    "shot_id": str(r.shot_id) if r.shot_id else None,
                    "usage_role": r.usage_role,
                }
                for r in refs
            ],
        },
    )


def assess_hard_delete_candidates_action(
    db: Session,
    *,
    user_id: uuid.UUID,
    candidate_ids: list[uuid.UUID],
) -> PolicyAssessment:
    cands = list(
        db.scalars(
            select(GenerationCandidate).where(
                GenerationCandidate.id.in_(candidate_ids),
                GenerationCandidate.user_id == user_id,
            )
        ).all()
    )
    total_bytes = sum(int(c.file_size_bytes or 0) for c in cands)
    return PolicyAssessment(
        action_type="hard_delete_candidates",
        risk_level="L2",
        requires_approval=True,
        title=f"审批：永久物理删除 {len(cands)} 条抽卡候选历史",
        summary=(
            f"将不可恢复地删除 {len(cands)} 条抽卡候选记录及底层媒体文件"
            f"（共 {total_bytes} 字节），需人工审批确认。"
        ),
        estimated_cost_usd=Decimal("0.000000"),
        impact_summary={
            "candidate_count": len(cands),
            "candidate_ids": [str(c.id) for c in cands],
            "total_bytes": total_bytes,
        },
    )

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Asset, BudgetPolicy, Episode, Series, Shot, UsageLedger
from app.services.approval_service import create_approval_request
from app.services.episode_memory import build_episode_continuity_context
from app.services.policy_engine import (
    assess_batch_generation_action,
    assess_delete_asset_action,
    assess_hard_delete_candidates_action,
)
from app.services.proposal_service import (
    create_episode_script_diff_proposal,
    create_new_shots_proposal,
    create_shots_diff_proposal,
)


@dataclass(frozen=True, slots=True)
class ToolCallOutcome:
    ok: bool
    tool_name: str
    risk_level: str  # L0 | L1 | L2
    data: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None
    created_proposal_id: str | None = None
    created_approval_id: str | None = None


OPENAI_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_episode_overview",
            "description": "读取当前单集标题、剧本、编排模式、摘要与分镜数量（L0只读）",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_episode_shots",
            "description": "列出当前单集全部结构化分镜列表（L0只读）",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_continuity_context",
            "description": "读取跨集连载前情摘要、角色最新状态快照和绑定资产（L0只读）",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_usage_summary",
            "description": "查询当前用户近期调用费用和两级预算上限配置（L0只读）",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_create_shots",
            "description": (
                "根据用户创意或剧本，批量规划并生成【新增分镜】的变更预览 Diff 提案（L1），"
                "用户点击应用后即可一键写入分镜表。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string"},
                    "shots": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "order_index": {"type": "integer"},
                                "title": {"type": "string"},
                                "narration_or_dialogue": {"type": "string"},
                                "visual_prompt": {"type": "string"},
                                "emotion": {"type": "string"},
                                "camera_movement": {"type": "string"},
                                "motion_mode": {
                                    "type": "string",
                                    "enum": ["static", "ken_burns_2_5d", "i2v"],
                                },
                                "duration_sec": {"type": "number"},
                            },
                            "required": ["title", "narration_or_dialogue", "visual_prompt"],
                        },
                    },
                },
                "required": ["summary", "shots"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_shots_diff",
            "description": (
                "生成分镜修改的结构化变更预览 Diff 提案（L1），绝不直接覆盖正式分镜表，"
                "需用户点击应用后生效。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string"},
                    "updates": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "shot_id": {"type": "string"},
                                "changes": {"type": "object"},
                            },
                            "required": ["shot_id", "changes"],
                        },
                    },
                },
                "required": ["summary", "updates"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_episode_script_diff",
            "description": "生成剧集剧本或连载记忆的 Diff 变更提案（L1），需用户点应用才覆写。",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string"},
                    "changes": {"type": "object"},
                },
                "required": ["summary", "changes"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_batch_generation",
            "description": (
                "申请发起高成本批量多模态生成或全自动一条龙（L2），"
                "强制生成人工审批卡片（含预估费用），严禁绕过审批直接执行。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "run_type": {
                        "type": "string",
                        "enum": [
                            "gen_images",
                            "gen_videos",
                            "gen_audio",
                            "gen_bgm",
                            "full_auto_pipeline",
                        ],
                    },
                    "shot_ids": {"type": "array", "items": {"type": "string"}},
                    "params": {"type": "object"},
                },
                "required": ["run_type"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_delete_asset",
            "description": "申请删除跨项目资产（L2 破坏性动作，强制走人工审批展示引用影响）。",
            "parameters": {
                "type": "object",
                "properties": {"asset_id": {"type": "string"}},
                "required": ["asset_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_hard_delete_candidates",
            "description": "申请永久物理删除抽卡历史记录与媒体文件（L2 破坏性动作，强制审批）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "candidate_ids": {"type": "array", "items": {"type": "string"}}
                },
                "required": ["candidate_ids"],
            },
        },
    },
]


class ToolGateway:
    """Single security & policy choke-point for every Agent tool execution."""

    def __init__(
        self,
        db: Session,
        *,
        user_id: uuid.UUID,
        episode: Episode,
        thread_id: uuid.UUID | None = None,
    ) -> None:
        self.db = db
        self.user_id = user_id
        self.episode = episode
        self.thread_id = thread_id

    def execute(self, tool_name: str, args: dict[str, Any]) -> ToolCallOutcome:
        try:
            if tool_name == "get_episode_overview":
                return self._get_episode_overview()
            if tool_name == "list_episode_shots":
                return self._list_episode_shots()
            if tool_name == "get_continuity_context":
                return self._get_continuity_context()
            if tool_name == "get_usage_summary":
                return self._get_usage_summary()
            if tool_name == "propose_create_shots":
                return self._propose_create_shots(args)
            if tool_name == "propose_shots_diff":
                return self._propose_shots_diff(args)
            if tool_name == "propose_episode_script_diff":
                return self._propose_episode_script_diff(args)
            if tool_name == "request_batch_generation":
                return self._request_batch_generation(args)
            if tool_name == "request_delete_asset":
                return self._request_delete_asset(args)
            if tool_name == "request_hard_delete_candidates":
                return self._request_hard_delete_candidates(args)

            return ToolCallOutcome(
                ok=False,
                tool_name=tool_name,
                risk_level="L0",
                error_code="UNKNOWN_TOOL",
                error_message=f"未知或未授权的工具: {tool_name}",
            )
        except Exception as exc:
            return ToolCallOutcome(
                ok=False,
                tool_name=tool_name,
                risk_level="L1",
                error_code="TOOL_EXECUTION_ERROR",
                error_message=str(exc),
            )

    def _get_episode_overview(self) -> ToolCallOutcome:
        shot_count = (
            self.db.scalar(
                select(func.count(Shot.id)).where(
                    Shot.episode_id == self.episode.id,
                    Shot.user_id == self.user_id,
                    Shot.deleted_at.is_(None),
                )
            )
            or 0
        )
        return ToolCallOutcome(
            ok=True,
            tool_name="get_episode_overview",
            risk_level="L0",
            data={
                "episode_id": str(self.episode.id),
                "episode_number": self.episode.episode_number,
                "title": self.episode.title,
                "workflow_mode": self.episode.workflow_mode,
                "shot_count": int(shot_count),
                "version": self.episode.version,
            },
        )

    def _list_episode_shots(self) -> ToolCallOutcome:
        shots = list(
            self.db.scalars(
                select(Shot)
                .where(
                    Shot.episode_id == self.episode.id,
                    Shot.user_id == self.user_id,
                    Shot.deleted_at.is_(None),
                )
                .order_by(Shot.order_index.asc())
            ).all()
        )
        return ToolCallOutcome(
            ok=True,
            tool_name="list_episode_shots",
            risk_level="L0",
            data={
                "shots": [
                    {
                        "shot_id": str(s.id),
                        "order_index": s.order_index,
                        "title": s.title,
                        "narration_or_dialogue": s.narration_or_dialogue,
                        "visual_prompt": s.visual_prompt,
                        "emotion": s.emotion,
                        "motion_mode": s.motion_mode,
                        "duration_sec": s.duration_sec,
                        "is_user_edited": s.is_user_edited,
                        "version": s.version,
                    }
                    for s in shots
                ]
            },
        )

    def _get_continuity_context(self) -> ToolCallOutcome:
        series = self.db.get(Series, self.episode.series_id)
        if series is None or series.user_id != self.user_id:
            return ToolCallOutcome(
                ok=False,
                tool_name="get_continuity_context",
                risk_level="L0",
                error_code="NOT_FOUND",
                error_message="剧集不存在。",
            )
        ctx = build_episode_continuity_context(self.db, series, self.episode)
        return ToolCallOutcome(
            ok=True,
            tool_name="get_continuity_context",
            risk_level="L0",
            data=ctx,
        )

    def _get_usage_summary(self) -> ToolCallOutcome:
        policy = self.db.scalar(
            select(BudgetPolicy).where(BudgetPolicy.user_id == self.user_id)
        )
        total_spent = self.db.scalar(
            select(func.coalesce(func.sum(UsageLedger.estimated_cost_usd), 0)).where(
                UsageLedger.user_id == self.user_id,
                UsageLedger.status == "succeeded",
            )
        )
        return ToolCallOutcome(
            ok=True,
            tool_name="get_usage_summary",
            risk_level="L0",
            data={
                "total_spent_usd": str(Decimal(str(total_spent or 0))),
                "default_batch_limit_usd": (
                    str(policy.default_batch_limit_usd) if policy else "5.000000"
                ),
                "daily_limit_usd": str(policy.daily_limit_usd) if policy else "20.000000",
                "monthly_limit_usd": str(policy.monthly_limit_usd) if policy else "200.000000",
            },
        )

    def _propose_create_shots(self, args: dict[str, Any]) -> ToolCallOutcome:
        summary = str(args.get("summary") or "Agent 新增分镜提案")
        shots = list(args.get("shots") or [])
        proposal = create_new_shots_proposal(
            self.db,
            user_id=self.user_id,
            episode=self.episode,
            summary=summary,
            new_shots=shots,
            thread_id=self.thread_id,
        )
        return ToolCallOutcome(
            ok=True,
            tool_name="propose_create_shots",
            risk_level="L1",
            created_proposal_id=str(proposal.id),
            data={
                "status": "PROPOSAL_CREATED",
                "proposal_id": str(proposal.id),
                "summary": proposal.summary,
                "change_count": len(proposal.diff_payload_json),
                "diff_preview": proposal.diff_payload_json,
            },
        )

    def _propose_shots_diff(self, args: dict[str, Any]) -> ToolCallOutcome:
        summary = str(args.get("summary") or "Agent 分镜优化提案")
        updates = list(args.get("updates") or [])
        proposal = create_shots_diff_proposal(
            self.db,
            user_id=self.user_id,
            episode=self.episode,
            summary=summary,
            shot_updates=updates,
            thread_id=self.thread_id,
        )
        return ToolCallOutcome(
            ok=True,
            tool_name="propose_shots_diff",
            risk_level="L1",
            created_proposal_id=str(proposal.id),
            data={
                "status": "PROPOSAL_CREATED",
                "proposal_id": str(proposal.id),
                "summary": proposal.summary,
                "change_count": len(proposal.diff_payload_json),
                "has_user_edited_overwrite": proposal.has_user_edited_overwrite,
                "diff_preview": proposal.diff_payload_json,
            },
        )

    def _propose_episode_script_diff(self, args: dict[str, Any]) -> ToolCallOutcome:
        summary = str(args.get("summary") or "Agent 剧本优化提案")
        changes = dict(args.get("changes") or {})
        proposal = create_episode_script_diff_proposal(
            self.db,
            user_id=self.user_id,
            episode=self.episode,
            summary=summary,
            changes=changes,
            thread_id=self.thread_id,
        )
        return ToolCallOutcome(
            ok=True,
            tool_name="propose_episode_script_diff",
            risk_level="L1",
            created_proposal_id=str(proposal.id),
            data={
                "status": "PROPOSAL_CREATED",
                "proposal_id": str(proposal.id),
                "summary": proposal.summary,
                "diff_preview": proposal.diff_payload_json,
            },
        )

    def _request_batch_generation(self, args: dict[str, Any]) -> ToolCallOutcome:
        run_type = str(args.get("run_type") or "gen_images")
        raw_shot_ids = args.get("shot_ids")
        shot_uuids = [uuid.UUID(str(s)) for s in raw_shot_ids] if raw_shot_ids else None
        assessment = assess_batch_generation_action(
            self.db,
            user_id=self.user_id,
            episode=self.episode,
            run_type=run_type,
            shot_ids=shot_uuids,
        )
        approval = create_approval_request(
            self.db,
            user_id=self.user_id,
            assessment=assessment,
            action_payload={
                "episode_id": str(self.episode.id),
                "run_type": run_type,
                "shot_ids": [str(u) for u in shot_uuids] if shot_uuids else None,
                "params": dict(args.get("params") or {}),
            },
            episode_id=self.episode.id,
            thread_id=self.thread_id,
        )
        return ToolCallOutcome(
            ok=True,
            tool_name="request_batch_generation",
            risk_level="L2",
            created_approval_id=str(approval.id),
            data={
                "status": "PENDING_APPROVAL",
                "approval_id": str(approval.id),
                "action_type": approval.action_type,
                "title": approval.title,
                "estimated_cost_usd": str(approval.estimated_cost_usd),
                "impact_summary": approval.impact_summary_json,
            },
        )

    def _request_delete_asset(self, args: dict[str, Any]) -> ToolCallOutcome:
        asset_id = uuid.UUID(str(args.get("asset_id")))
        asset = self.db.scalar(
            select(Asset).where(
                Asset.id == asset_id,
                Asset.user_id == self.user_id,
                Asset.deleted_at.is_(None),
            )
        )
        if asset is None:
            return ToolCallOutcome(
                ok=False,
                tool_name="request_delete_asset",
                risk_level="L2",
                error_code="NOT_FOUND",
                error_message="目标资产不存在。",
            )
        assessment = assess_delete_asset_action(self.db, user_id=self.user_id, asset=asset)
        approval = create_approval_request(
            self.db,
            user_id=self.user_id,
            assessment=assessment,
            action_payload={"asset_id": str(asset.id)},
            episode_id=self.episode.id,
            thread_id=self.thread_id,
        )
        return ToolCallOutcome(
            ok=True,
            tool_name="request_delete_asset",
            risk_level="L2",
            created_approval_id=str(approval.id),
            data={
                "status": "PENDING_APPROVAL",
                "approval_id": str(approval.id),
                "title": approval.title,
                "impact_summary": approval.impact_summary_json,
            },
        )

    def _request_hard_delete_candidates(self, args: dict[str, Any]) -> ToolCallOutcome:
        cand_ids = [uuid.UUID(str(c)) for c in args.get("candidate_ids") or []]
        if not cand_ids:
            return ToolCallOutcome(
                ok=False,
                tool_name="request_hard_delete_candidates",
                risk_level="L2",
                error_code="INVALID_PARAMS",
                error_message="candidate_ids 不能为空。",
            )
        assessment = assess_hard_delete_candidates_action(
            self.db, user_id=self.user_id, candidate_ids=cand_ids
        )
        approval = create_approval_request(
            self.db,
            user_id=self.user_id,
            assessment=assessment,
            action_payload={"candidate_ids": [str(c) for c in cand_ids]},
            episode_id=self.episode.id,
            thread_id=self.thread_id,
        )
        return ToolCallOutcome(
            ok=True,
            tool_name="request_hard_delete_candidates",
            risk_level="L2",
            created_approval_id=str(approval.id),
            data={
                "status": "PENDING_APPROVAL",
                "approval_id": str(approval.id),
                "title": approval.title,
                "impact_summary": approval.impact_summary_json,
            },
        )

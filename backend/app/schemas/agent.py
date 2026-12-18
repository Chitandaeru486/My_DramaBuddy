from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ProposalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    thread_id: uuid.UUID | None
    episode_id: uuid.UUID
    trace_id: str
    summary: str
    target_scope: str
    base_versions_json: dict[str, Any]
    diff_payload_json: list[dict[str, Any]]
    has_user_edited_overwrite: bool
    status: str
    applied_at: datetime | None
    rejected_at: datetime | None
    rejection_reason: str | None
    created_at: datetime
    updated_at: datetime


class ProposalRejectRequest(BaseModel):
    reason: str = Field(default="", max_length=300)


class ApprovalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    trace_id: str
    thread_id: uuid.UUID | None
    episode_id: uuid.UUID | None
    action_type: str
    risk_level: str
    title: str
    summary: str
    impact_summary_json: dict[str, Any]
    estimated_cost_usd: Decimal
    action_payload_json: dict[str, Any]
    status: str
    decision_note: str | None
    decided_at: datetime | None
    executed_result_json: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class ApprovalDecisionRequest(BaseModel):
    approve: bool
    decision_note: str = Field(default="", max_length=300)
    execute_inline: bool = False


class AgentThreadCreateRequest(BaseModel):
    title: str = Field(default="剧集创作副驾驶", min_length=1, max_length=200)


class AgentThreadResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    series_id: uuid.UUID
    episode_id: uuid.UUID
    title: str
    status: str
    created_at: datetime
    updated_at: datetime


class AgentMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    thread_id: uuid.UUID
    trace_id: str
    role: str
    content: str
    tool_name: str | None
    tool_args_json: dict[str, Any]
    tool_result_json: dict[str, Any]
    step_index: int
    guardrail_event: str | None
    created_at: datetime


class AgentChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=10000)
    credential_id: uuid.UUID | None = None
    max_steps: int = Field(default=10, ge=1, le=20)
    max_consecutive_tool_errors: int = Field(default=3, ge=1, le=10)
    turn_timeout_sec: float = Field(default=90.0, gt=0, le=300.0)


class AgentChatResponse(BaseModel):
    thread_id: uuid.UUID
    trace_id: str
    assistant_message: str
    steps_executed: int
    guardrail_triggered: str | None
    created_proposal_ids: list[str]
    created_approval_ids: list[str]

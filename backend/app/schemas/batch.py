from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

BatchRunType = Literal[
    "split_shots",
    "gen_images",
    "gen_videos",
    "gen_audio",
    "gen_bgm",
    "render_mp4",
    "full_auto_pipeline",
]


class BatchRunCreateRequest(BaseModel):
    run_type: BatchRunType
    shot_ids: list[uuid.UUID] | None = None
    credential_map: dict[str, str] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    shot_params_override: dict[str, dict[str, Any]] = Field(default_factory=dict)
    budget_limit_usd: Decimal | None = Field(default=None, gt=0)
    client_request_id: str | None = Field(default=None, max_length=120)
    execute_inline: bool = False


class AsyncTaskResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    batch_run_id: uuid.UUID
    trace_id: str
    episode_id: uuid.UUID
    shot_id: uuid.UUID | None
    stage_name: str
    stage_order: int
    task_type: str
    idempotency_key: str
    status: str
    provider: str
    model_name: str
    attempt_count: int
    max_attempts: int
    recovery_count: int
    lease_owner: str | None
    lease_epoch: int
    external_job_id: str | None
    poll_count: int
    result_candidate_id: uuid.UUID | None
    result_render_id: uuid.UUID | None
    result_json: dict[str, Any]
    estimated_cost_usd: Decimal
    latency_ms: int | None
    error_code: str | None
    error_message: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime


class BatchRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    trace_id: str
    series_id: uuid.UUID
    episode_id: uuid.UUID
    run_type: str
    workflow_mode: str
    status: str
    current_stage: str | None
    cancel_requested: bool
    budget_limit_usd: Decimal
    budget_spent_usd: Decimal
    budget_extra_approved_usd: Decimal
    total_items: int
    succeeded_items: int
    failed_items: int
    cancelled_items: int
    pause_detail_json: dict[str, Any] = Field(default_factory=dict)
    error_summary: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime
    tasks: list[AsyncTaskResponse] = Field(default_factory=list)


class TaskRetryRequest(BaseModel):
    override_params: dict[str, Any] = Field(default_factory=dict)
    execute_inline: bool = False


class BatchResumeBudgetRequest(BaseModel):
    extra_batch_budget_usd: Decimal = Field(default=Decimal("0.000000"), ge=0)
    extra_daily_budget_usd: Decimal = Field(default=Decimal("0.000000"), ge=0)
    extra_monthly_budget_usd: Decimal = Field(default=Decimal("0.000000"), ge=0)
    execute_inline: bool = False


class RenderExportResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    series_id: uuid.UUID
    episode_id: uuid.UUID
    batch_run_id: uuid.UUID | None
    trace_id: str
    status: str
    storage_key: str | None
    mime_type: str
    file_size_bytes: int | None
    duration_sec: float | None
    sha256: str | None
    manifest_json: dict[str, Any]
    error_message: str | None
    created_at: datetime
    updated_at: datetime

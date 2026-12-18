from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

MotionMode = Literal["static", "ken_burns_2_5d", "i2v"]
CandidateMediaType = Literal["image", "video", "tts", "bgm", "sfx"]
CandidateStatus = Literal["queued", "running", "succeeded", "failed"]


class ShotCreateRequest(BaseModel):
    order_index: int | None = Field(default=None, ge=1)
    title: str = Field(default="", max_length=200)
    narration_or_dialogue: str = Field(default="", max_length=5000)
    speaker_asset_id: uuid.UUID | None = None
    emotion: str = Field(default="neutral", max_length=60)
    visual_prompt: str = Field(default="", max_length=5000)
    camera_movement: str = Field(default="static", max_length=120)
    motion_mode: MotionMode = "ken_burns_2_5d"
    duration_sec: float = Field(default=4.0, gt=0.5, le=30.0)
    bgm_asset_id: uuid.UUID | None = None


class ShotUpdateRequest(BaseModel):
    order_index: int | None = Field(default=None, ge=1)
    title: str | None = Field(default=None, max_length=200)
    narration_or_dialogue: str | None = Field(default=None, max_length=5000)
    speaker_asset_id: uuid.UUID | None = None
    emotion: str | None = Field(default=None, max_length=60)
    visual_prompt: str | None = Field(default=None, max_length=5000)
    camera_movement: str | None = Field(default=None, max_length=120)
    motion_mode: MotionMode | None = None
    duration_sec: float | None = Field(default=None, gt=0.5, le=30.0)
    bgm_asset_id: uuid.UUID | None = None
    expected_version: int | None = Field(default=None, ge=1)
    change_summary: str = Field(default="手动编辑分镜", max_length=300)


class ShotResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    episode_id: uuid.UUID
    order_index: int
    title: str
    narration_or_dialogue: str
    speaker_asset_id: uuid.UUID | None
    emotion: str
    visual_prompt: str
    camera_movement: str
    motion_mode: str
    duration_sec: float
    bgm_asset_id: uuid.UUID | None
    selected_image_candidate_id: uuid.UUID | None
    selected_video_candidate_id: uuid.UUID | None
    selected_tts_candidate_id: uuid.UUID | None
    is_user_edited: bool
    version: int
    created_at: datetime
    updated_at: datetime


class CandidateCreateRequest(BaseModel):
    media_type: CandidateMediaType
    provider: str = Field(min_length=1, max_length=50)
    model_name: str = Field(min_length=1, max_length=120)
    prompt_snapshot: str = Field(default="", max_length=10000)
    params_json: dict[str, Any] = Field(default_factory=dict)
    status: CandidateStatus = "succeeded"
    error_code: str | None = Field(default=None, max_length=60)
    error_message: str | None = Field(default=None, max_length=2000)
    latency_ms: int | None = Field(default=None, ge=0)
    estimated_cost_usd: Decimal = Field(default=Decimal("0.000000"), ge=0)
    auto_select: bool = False


class CandidateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    shot_id: uuid.UUID | None
    asset_id: uuid.UUID | None
    media_type: str
    provider: str
    model_name: str
    prompt_snapshot: str
    params_json: dict[str, Any]
    storage_key: str | None
    mime_type: str | None
    file_size_bytes: int | None
    status: str
    error_code: str | None
    error_message: str | None
    latency_ms: int | None
    estimated_cost_usd: Decimal
    trace_id: str
    deleted_at: datetime | None
    created_at: datetime

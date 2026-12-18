from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

WorkflowMode = Literal["staged", "full_auto"]
SeriesStatus = Literal["draft", "active", "archived"]
EpisodeStatus = Literal["draft", "in_progress", "completed"]


class SeriesCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    synopsis: str = Field(default="", max_length=10000)
    genre: str = Field(default="", max_length=80)
    visual_style_preset: str = Field(default="", max_length=200)
    default_workflow_mode: WorkflowMode = "staged"


class SeriesUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    synopsis: str | None = Field(default=None, max_length=10000)
    genre: str | None = Field(default=None, max_length=80)
    visual_style_preset: str | None = Field(default=None, max_length=200)
    default_workflow_mode: WorkflowMode | None = None
    status: SeriesStatus | None = None


class SeriesResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    synopsis: str
    genre: str
    visual_style_preset: str
    default_workflow_mode: str
    status: str
    episode_count: int = 0
    created_at: datetime
    updated_at: datetime


class EpisodeCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    episode_number: int | None = Field(default=None, ge=1)
    script_content: str = Field(default="", max_length=100000)
    workflow_mode: WorkflowMode | None = None
    recap_summary: dict[str, Any] = Field(default_factory=dict)
    character_state_snapshot: list[dict[str, Any]] = Field(default_factory=list)


class EpisodeUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    script_content: str | None = Field(default=None, max_length=100000)
    workflow_mode: WorkflowMode | None = None
    recap_summary: dict[str, Any] | None = None
    character_state_snapshot: list[dict[str, Any]] | None = None
    status: EpisodeStatus | None = None
    expected_version: int | None = Field(default=None, ge=1)
    change_summary: str = Field(default="手动更新剧集草稿", max_length=300)


class EpisodeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    series_id: uuid.UUID
    episode_number: int
    title: str
    script_content: str
    workflow_mode: str
    recap_summary: dict[str, Any]
    character_state_snapshot: list[dict[str, Any]]
    status: str
    version: int
    created_at: datetime
    updated_at: datetime


class DraftRevisionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    target_type: str
    target_id: uuid.UUID
    version_number: int
    snapshot_json: dict[str, Any]
    change_summary: str
    change_source: str
    trace_id: str
    created_at: datetime


class ContinuityContextResponse(BaseModel):
    series_id: str
    series_title: str
    visual_style_preset: str
    current_episode_id: str
    current_episode_number: int
    previous_episode_recaps: list[dict[str, Any]]
    latest_character_states: list[dict[str, Any]]
    bound_assets: list[dict[str, Any]]

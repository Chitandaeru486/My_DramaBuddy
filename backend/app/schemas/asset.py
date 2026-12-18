from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

AssetType = Literal["character", "scene", "style", "bgm", "sfx"]
AssetSourceType = Literal["user_uploaded", "ai_generated"]


class AssetCreateRequest(BaseModel):
    asset_type: AssetType
    name: str = Field(min_length=1, max_length=150)
    description: str = Field(default="", max_length=5000)
    prompt_tags: str = Field(default="", max_length=5000)
    voice_id: str | None = Field(default=None, max_length=120)
    source: AssetSourceType = "user_uploaded"
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class AssetUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=150)
    description: str | None = Field(default=None, max_length=5000)
    prompt_tags: str | None = Field(default=None, max_length=5000)
    voice_id: str | None = Field(default=None, max_length=120)
    metadata_json: dict[str, Any] | None = None


class AssetReferenceCreateRequest(BaseModel):
    series_id: uuid.UUID | None = None
    episode_id: uuid.UUID | None = None
    shot_id: uuid.UUID | None = None
    usage_role: AssetType


class AssetReferenceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    asset_id: uuid.UUID
    series_id: uuid.UUID | None
    episode_id: uuid.UUID | None
    shot_id: uuid.UUID | None
    usage_role: str
    created_at: datetime


class AssetResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    asset_type: str
    name: str
    description: str
    prompt_tags: str
    voice_id: str | None
    source: str
    primary_storage_key: str | None
    mime_type: str | None
    file_size_bytes: int | None
    sha256: str | None
    metadata_json: dict[str, Any]
    reference_count: int = 0
    created_at: datetime
    updated_at: datetime

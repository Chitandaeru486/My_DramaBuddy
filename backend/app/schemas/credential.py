from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ProviderType = Literal["mock", "openai_compat", "gemini", "kling", "fish_audio", "custom"]
CapabilityType = Literal["text", "image", "video", "tts", "music"]


class CredentialCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    provider: ProviderType
    capability: CapabilityType
    model_name: str = Field(min_length=1, max_length=120)
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str = Field(min_length=4, max_length=512)
    is_default: bool = False
    unit_price_config: dict[str, Any] = Field(default_factory=dict)


class CredentialUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    model_name: str | None = Field(default=None, min_length=1, max_length=120)
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, min_length=4, max_length=512)
    is_default: bool | None = None
    is_active: bool | None = None
    unit_price_config: dict[str, Any] | None = None


class CredentialResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    provider: str
    capability: str
    model_name: str
    base_url: str | None
    key_mask: str
    is_default: bool
    is_active: bool
    unit_price_config: dict[str, Any]
    last_tested_at: datetime | None
    last_test_status: str
    last_test_message: str | None
    last_test_latency_ms: int | None
    created_at: datetime
    updated_at: datetime


class CredentialTestResponse(BaseModel):
    ok: bool
    status: str
    error_code: str | None = None
    message: str
    latency_ms: int
    credential: CredentialResponse

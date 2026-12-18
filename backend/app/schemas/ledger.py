from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class BudgetPolicyUpdateRequest(BaseModel):
    default_batch_limit_usd: Decimal = Field(gt=0, max_digits=12, decimal_places=6)
    daily_limit_usd: Decimal = Field(gt=0, max_digits=12, decimal_places=6)
    monthly_limit_usd: Decimal = Field(gt=0, max_digits=12, decimal_places=6)
    currency: str = Field(default="USD", min_length=3, max_length=10)


class BudgetPolicyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    default_batch_limit_usd: Decimal
    daily_limit_usd: Decimal
    monthly_limit_usd: Decimal
    currency: str
    updated_at: datetime


class UsageLedgerItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    trace_id: str
    series_id: uuid.UUID | None
    episode_id: uuid.UUID | None
    shot_id: uuid.UUID | None
    batch_run_id: uuid.UUID | None
    task_id: uuid.UUID | None
    credential_id: uuid.UUID | None
    trigger_source: str
    provider: str
    model_name: str
    capability: str
    input_tokens: int
    output_tokens: int
    media_units: Decimal
    latency_ms: int
    estimated_cost_usd: Decimal
    status: str
    error_code: str | None
    created_at: datetime


class UsageLedgerListResponse(BaseModel):
    items: list[UsageLedgerItemResponse]
    total_calls: int
    total_estimated_cost_usd: Decimal
    avg_latency_ms: float

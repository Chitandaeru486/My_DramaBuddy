from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any


@dataclass(frozen=True, slots=True)
class ProviderContext:
    provider: str
    model_name: str
    api_key: str
    base_url: str | None = None
    unit_price_config: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TextGenerationResult:
    text: str
    structured_json: dict[str, Any] | None
    input_tokens: int
    output_tokens: int
    latency_ms: int
    estimated_cost_usd: Decimal


@dataclass(frozen=True, slots=True)
class MediaGenerationResult:
    raw_bytes: bytes
    mime_type: str
    filename: str
    latency_ms: int
    estimated_cost_usd: Decimal
    media_units: Decimal = Decimal("1.0000")
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ExternalJobSubmission:
    external_job_id: str
    provider_request_id: str
    estimated_cost_usd: Decimal
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ExternalJobPollResult:
    state: str  # "pending" | "running" | "succeeded" | "failed"
    media: MediaGenerationResult | None = None
    error_code: str | None = None
    error_message: str | None = None


class ProviderAdapter(ABC):
    """Strict single-provider adapter. Implementations must never switch models silently."""

    def __init__(self, ctx: ProviderContext) -> None:
        self.ctx = ctx

    @abstractmethod
    def split_episode_script(
        self,
        *,
        script_content: str,
        continuity_context: dict[str, Any],
        params: dict[str, Any],
    ) -> TextGenerationResult:
        raise NotImplementedError

    @abstractmethod
    def generate_image(
        self,
        *,
        prompt: str,
        params: dict[str, Any],
        provider_request_id: str,
    ) -> MediaGenerationResult:
        raise NotImplementedError

    @abstractmethod
    def submit_video_job(
        self,
        *,
        image_bytes: bytes,
        prompt: str,
        duration_sec: float,
        params: dict[str, Any],
        provider_request_id: str,
    ) -> ExternalJobSubmission:
        raise NotImplementedError

    @abstractmethod
    def poll_video_job(self, *, external_job_id: str) -> ExternalJobPollResult:
        raise NotImplementedError

    def cancel_video_job(self, *, external_job_id: str) -> bool:
        """Best-effort upstream cancellation hook."""
        return False

    @abstractmethod
    def generate_tts(
        self,
        *,
        text: str,
        voice_id: str | None,
        emotion: str,
        params: dict[str, Any],
        provider_request_id: str,
    ) -> MediaGenerationResult:
        raise NotImplementedError

    @abstractmethod
    def generate_bgm(
        self,
        *,
        prompt: str,
        duration_sec: float,
        params: dict[str, Any],
        provider_request_id: str,
    ) -> MediaGenerationResult:
        raise NotImplementedError


class ProviderCallbackAdapter(ABC):
    """Reserved webhook callback abstraction for future cloud deployment."""

    @abstractmethod
    def parse_webhook(self, *, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

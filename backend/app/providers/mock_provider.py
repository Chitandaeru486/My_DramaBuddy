from __future__ import annotations

import hashlib
import io
import math
import struct
import threading
import time
import wave
import zlib
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.providers.base import (
    ExternalJobPollResult,
    ExternalJobSubmission,
    MediaGenerationResult,
    ProviderAdapter,
    ProviderContext,
    TextGenerationResult,
)
from app.providers.errors import ProviderError


def generate_synthetic_png(
    *,
    width: int = 320,
    height: int = 180,
    seed_text: str = "shot",
) -> bytes:
    """Create a valid, deterministic RGB PNG image using Python stdlib only."""
    digest = hashlib.sha256(seed_text.encode("utf-8")).digest()
    base_r, base_g, base_b = 40 + (digest[0] % 160), 40 + (digest[1] % 160), 50 + (digest[2] % 160)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    raw_rows = bytearray()
    for y in range(height):
        raw_rows.append(0)  # filter type None
        grad = int((y / max(1, height - 1)) * 55)
        r = min(255, base_r + grad)
        g = min(255, base_g + (grad // 2))
        b = min(255, base_b + (55 - grad))
        row_pixel = bytes((r, g, b))
        raw_rows.extend(row_pixel * width)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


def generate_synthetic_wav(
    *,
    duration_sec: float = 1.5,
    frequency_hz: float = 440.0,
    sample_rate: int = 16000,
    amplitude: float = 0.25,
) -> bytes:
    """Create a valid, playable 16-bit mono PCM WAV buffer."""
    total_frames = max(sample_rate // 4, int(duration_sec * sample_rate))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(total_frames):
            t = i / sample_rate
            sample = int(32767 * amplitude * math.sin(2.0 * math.pi * frequency_hz * t))
            frames.extend(struct.pack("<h", sample))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


@dataclass
class _MockExternalJobState:
    external_job_id: str
    provider_request_id: str
    prompt: str
    duration_sec: float
    polls_required: int
    poll_count: int = 0
    cancelled: bool = False
    fail_on_poll_error_code: str | None = None
    image_bytes: bytes = b""
    estimated_cost_usd: Decimal = Decimal("0.250000")


class MockProviderState:
    """Thread-safe deterministic state for zero-cost testing & fault injection."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.transient_failures: dict[str, int] = {}
        self.submit_counts: dict[str, int] = {}
        self.jobs: dict[str, _MockExternalJobState] = {}
        self.request_to_job_id: dict[str, str] = {}
        self.cancelled_jobs: set[str] = set()

    def reset(self) -> None:
        with self._lock:
            self.transient_failures.clear()
            self.submit_counts.clear()
            self.jobs.clear()
            self.request_to_job_id.clear()
            self.cancelled_jobs.clear()

    def check_transient_failure(self, key: str, fail_times: int, error_code: str) -> None:
        if fail_times <= 0:
            return
        with self._lock:
            seen = self.transient_failures.get(key, 0)
            if seen < fail_times:
                self.transient_failures[key] = seen + 1
                raise ProviderError(
                    error_code,
                    f"Mock 模拟瞬时错误 {error_code}（第 {seen + 1}/{fail_times} 次）",
                )

    def create_video_job(
        self,
        *,
        provider_request_id: str,
        prompt: str,
        duration_sec: float,
        polls_required: int,
        fail_on_poll_error_code: str | None,
        image_bytes: bytes,
        estimated_cost_usd: Decimal,
    ) -> _MockExternalJobState:
        with self._lock:
            self.submit_counts[provider_request_id] = (
                self.submit_counts.get(provider_request_id, 0) + 1
            )
            digest = hashlib.sha1(provider_request_id.encode()).hexdigest()[:12]
            count = self.submit_counts[provider_request_id]
            job_id = f"mock_i2v_{digest}_{count}"
            state = _MockExternalJobState(
                external_job_id=job_id,
                provider_request_id=provider_request_id,
                prompt=prompt,
                duration_sec=duration_sec,
                polls_required=max(1, polls_required),
                fail_on_poll_error_code=fail_on_poll_error_code,
                image_bytes=image_bytes,
                estimated_cost_usd=estimated_cost_usd,
            )
            self.jobs[job_id] = state
            self.request_to_job_id[provider_request_id] = job_id
            return state

    def poll_video_job(self, external_job_id: str) -> tuple[str, _MockExternalJobState | None]:
        with self._lock:
            job = self.jobs.get(external_job_id)
            if job is None:
                return "missing", None
            if job.cancelled:
                return "cancelled", job
            job.poll_count += 1
            if job.poll_count < job.polls_required:
                return "running", job
            if job.fail_on_poll_error_code:
                return "failed", job
            return "succeeded", job

    def cancel_video_job(self, external_job_id: str) -> bool:
        with self._lock:
            job = self.jobs.get(external_job_id)
            if job is None:
                return False
            job.cancelled = True
            self.cancelled_jobs.add(external_job_id)
            return True


MOCK_STATE = MockProviderState()


class MockProviderAdapter(ProviderAdapter):
    """Controllable zero-cost multimodal provider for local dev & fault injection."""

    def __init__(self, ctx: ProviderContext) -> None:
        super().__init__(ctx)
        if "invalid" in ctx.api_key.lower():
            raise ProviderError("INVALID_API_KEY", "Mock API Key 无效。")

    def _maybe_trigger_fault(self, *, key: str, prompt: str, params: dict[str, Any]) -> None:
        sim_error = params.get("simulate_error")
        if sim_error:
            raise ProviderError(
                str(sim_error),
                f"Mock 模拟错误：{sim_error}（未私自切换模型）",
            )
        if "[MODERATION_BLOCK]" in prompt:
            raise ProviderError(
                "CONTENT_MODERATION",
                "画面描述触发内容安全审核拦截，请调整提示词后单独重试该镜。",
            )
        fail_times = int(params.get("fail_times", 0) or 0)
        fail_code = str(params.get("fail_error_code") or "RATE_LIMITED")
        MOCK_STATE.check_transient_failure(key, fail_times, fail_code)

    def _unit_cost(self, key: str, default: str) -> Decimal:
        val = self.ctx.unit_price_config.get(key)
        if val is None:
            return Decimal(default)
        return Decimal(str(val))

    def split_episode_script(
        self,
        *,
        script_content: str,
        continuity_context: dict[str, Any],
        params: dict[str, Any],
    ) -> TextGenerationResult:
        started = time.perf_counter()
        self._maybe_trigger_fault(
            key=f"split:{continuity_context.get('current_episode_id', 'ep')}",
            prompt=script_content,
            params=params,
        )

        lines = [line.strip() for line in script_content.splitlines() if line.strip()]
        if not lines:
            lines = ["镜头一：开场环境建立，雨夜古镇霓虹闪烁。"]

        style = continuity_context.get("visual_style_preset") or "anime cinematic"
        shots_payload = []
        for idx, line in enumerate(lines, start=1):
            shots_payload.append(
                {
                    "order_index": idx,
                    "title": f"第{idx}镜",
                    "narration_or_dialogue": line,
                    "emotion": "dramatic" if idx % 2 == 1 else "calm",
                    "visual_prompt": f"{style}, comic drama panel {idx}: {line}",
                    "camera_movement": "zoom_in" if idx % 2 == 1 else "pan_right",
                    "motion_mode": "ken_burns_2_5d",
                    "duration_sec": 2.5,
                }
            )

        recap_summary = {
            "summary_text": f"本集共拆解 {len(shots_payload)} 个镜头，承接前情推进主线剧情。",
            "key_events": [line[:40] for line in lines[:3]],
            "unresolved_hooks": ["下一集悬念待揭晓"],
        }

        latency_ms = max(10, int((time.perf_counter() - started) * 1000))
        cost = self._unit_cost("per_split_call", "0.010000")
        return TextGenerationResult(
            text=f"Generated {len(shots_payload)} shots",
            structured_json={"shots": shots_payload, "recap_summary": recap_summary},
            input_tokens=max(50, len(script_content)),
            output_tokens=len(shots_payload) * 60,
            latency_ms=latency_ms,
            estimated_cost_usd=cost,
        )

    def generate_image(
        self,
        *,
        prompt: str,
        params: dict[str, Any],
        provider_request_id: str,
    ) -> MediaGenerationResult:
        started = time.perf_counter()
        self._maybe_trigger_fault(key=provider_request_id, prompt=prompt, params=params)
        delay_ms = int(params.get("simulate_delay_ms", 0) or 0)
        if delay_ms > 0:
            time.sleep(min(delay_ms, 5000) / 1000.0)

        seed = params.get("seed", 42)
        png_bytes = generate_synthetic_png(
            width=int(params.get("width", 640)),
            height=int(params.get("height", 360)),
            seed_text=f"{prompt}:{seed}:{provider_request_id}",
        )
        latency_ms = max(15, int((time.perf_counter() - started) * 1000))
        return MediaGenerationResult(
            raw_bytes=png_bytes,
            mime_type="image/png",
            filename=f"shot_{seed}.png",
            latency_ms=latency_ms,
            estimated_cost_usd=self._unit_cost("per_image", "0.040000"),
            media_units=Decimal("1.0000"),
            metadata={"seed": seed, "provider": "mock"},
        )

    def submit_video_job(
        self,
        *,
        image_bytes: bytes,
        prompt: str,
        duration_sec: float,
        params: dict[str, Any],
        provider_request_id: str,
    ) -> ExternalJobSubmission:
        self._maybe_trigger_fault(key=provider_request_id, prompt=prompt, params=params)
        polls_required = int(params.get("async_polls_required", 2) or 2)
        fail_on_poll = params.get("fail_on_poll_error_code")
        cost = self._unit_cost("per_video_clip", "0.250000")
        job = MOCK_STATE.create_video_job(
            provider_request_id=provider_request_id,
            prompt=prompt,
            duration_sec=duration_sec,
            polls_required=polls_required,
            fail_on_poll_error_code=str(fail_on_poll) if fail_on_poll else None,
            image_bytes=image_bytes,
            estimated_cost_usd=cost,
        )
        return ExternalJobSubmission(
            external_job_id=job.external_job_id,
            provider_request_id=provider_request_id,
            estimated_cost_usd=cost,
            metadata={"polls_required": job.polls_required},
        )

    def poll_video_job(self, *, external_job_id: str) -> ExternalJobPollResult:
        started = time.perf_counter()
        state, job = MOCK_STATE.poll_video_job(external_job_id)
        if state == "missing" or job is None:
            return ExternalJobPollResult(
                state="failed",
                error_code="PROVIDER_ERROR",
                error_message=f"外部任务不存在: {external_job_id}",
            )
        if state == "cancelled":
            return ExternalJobPollResult(
                state="failed",
                error_code="PROVIDER_ERROR",
                error_message="外部任务已取消。",
            )
        if state == "running":
            return ExternalJobPollResult(state="running")
        if state == "failed":
            return ExternalJobPollResult(
                state="failed",
                error_code=job.fail_on_poll_error_code or "PROVIDER_ERROR",
                error_message="上游图生视频渲染失败（Mock 模拟）。",
            )

        # Render a genuine tiny MP4 from the source PNG using FFmpeg so episode synthesis works!
        from app.services.ffmpeg_renderer import render_bytes_to_mp4_bytes

        img_data = job.image_bytes or generate_synthetic_png(seed_text=job.prompt)
        mp4_bytes = render_bytes_to_mp4_bytes(
            image_bytes=img_data,
            duration_sec=min(max(job.duration_sec, 1.0), 6.0),
            camera_movement="zoom_in",
        )
        latency_ms = max(20, int((time.perf_counter() - started) * 1000))
        return ExternalJobPollResult(
            state="succeeded",
            media=MediaGenerationResult(
                raw_bytes=mp4_bytes,
                mime_type="video/mp4",
                filename=f"{external_job_id}.mp4",
                latency_ms=latency_ms,
                estimated_cost_usd=job.estimated_cost_usd,
                media_units=Decimal(str(round(job.duration_sec, 2))),
                metadata={"external_job_id": external_job_id, "polls": job.poll_count},
            ),
        )

    def cancel_video_job(self, *, external_job_id: str) -> bool:
        return MOCK_STATE.cancel_video_job(external_job_id)

    def generate_tts(
        self,
        *,
        text: str,
        voice_id: str | None,
        emotion: str,
        params: dict[str, Any],
        provider_request_id: str,
    ) -> MediaGenerationResult:
        started = time.perf_counter()
        self._maybe_trigger_fault(key=provider_request_id, prompt=text, params=params)
        duration = float(params.get("duration_sec", max(1.2, min(4.0, len(text) * 0.12))))
        freq = 330.0 if emotion == "calm" else 440.0
        wav_bytes = generate_synthetic_wav(duration_sec=duration, frequency_hz=freq, amplitude=0.22)
        latency_ms = max(10, int((time.perf_counter() - started) * 1000))
        return MediaGenerationResult(
            raw_bytes=wav_bytes,
            mime_type="audio/wav",
            filename="tts_voice.wav",
            latency_ms=latency_ms,
            estimated_cost_usd=self._unit_cost("per_tts", "0.015000"),
            media_units=Decimal(str(max(1, len(text)))),
            metadata={"voice_id": voice_id or "mock_default", "emotion": emotion},
        )

    def generate_bgm(
        self,
        *,
        prompt: str,
        duration_sec: float,
        params: dict[str, Any],
        provider_request_id: str,
    ) -> MediaGenerationResult:
        started = time.perf_counter()
        self._maybe_trigger_fault(key=provider_request_id, prompt=prompt, params=params)
        wav_bytes = generate_synthetic_wav(
            duration_sec=min(max(duration_sec, 2.0), 10.0),
            frequency_hz=220.0,
            amplitude=0.14,
        )
        latency_ms = max(15, int((time.perf_counter() - started) * 1000))
        return MediaGenerationResult(
            raw_bytes=wav_bytes,
            mime_type="audio/wav",
            filename="ai_bgm.wav",
            latency_ms=latency_ms,
            estimated_cost_usd=self._unit_cost("per_bgm", "0.080000"),
            media_units=Decimal(str(round(duration_sec, 2))),
            metadata={"prompt": prompt},
        )

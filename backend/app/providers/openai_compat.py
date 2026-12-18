from __future__ import annotations

import base64
import json
import time
from decimal import Decimal
from typing import Any

import httpx

from app.providers.base import (
    ExternalJobPollResult,
    ExternalJobSubmission,
    MediaGenerationResult,
    ProviderAdapter,
    ProviderContext,
    TextGenerationResult,
)
from app.providers.errors import ProviderError


class OpenAICompatProviderAdapter(ProviderAdapter):
    """OpenAI-compatible multimodal HTTP adapter. Never switches model silently."""

    def __init__(
        self,
        ctx: ProviderContext,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        super().__init__(ctx)
        raw_base = (ctx.base_url or "https://api.openai.com/v1").strip().rstrip("/")
        for suffix in ("/chat/completions", "/models"):
            if raw_base.endswith(suffix):
                raw_base = raw_base[: -len(suffix)].rstrip("/")
        self._base_url = raw_base
        self._http_client = http_client

    def _headers(self, provider_request_id: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.ctx.api_key}",
            "Content-Type": "application/json",
        }
        if provider_request_id:
            headers["Idempotency-Key"] = provider_request_id
        return headers

    def _raise_for_http_error(self, resp: httpx.Response) -> None:
        body_lower = resp.text.lower()
        if resp.status_code in (401, 403):
            raise ProviderError("INVALID_API_KEY", f"认证失败（HTTP {resp.status_code}）。")
        if resp.status_code == 429:
            if "insufficient_quota" in body_lower:
                raise ProviderError("INSUFFICIENT_QUOTA", "上游账户余额不足，请充值后重试。")
            raise ProviderError("RATE_LIMITED", "上游返回 429 限流。")
        if resp.status_code == 400 and (
            "content_policy" in body_lower or "safety" in body_lower or "moderation" in body_lower
        ):
            raise ProviderError("CONTENT_MODERATION", "内容触发上游安全审查拦截，请修改提示词。")
        if resp.status_code == 404:
            raise ProviderError("MODEL_NOT_FOUND", f"模型不存在或端点不可用：{self.ctx.model_name}")
        if resp.status_code >= 500:
            raise ProviderError("UPSTREAM_5XX", f"上游服务错误（HTTP {resp.status_code}）。")
        if resp.status_code >= 400:
            raise ProviderError("PROVIDER_ERROR", f"上游请求失败（HTTP {resp.status_code}）。")

    def _post_json(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        provider_request_id: str | None = None,
        timeout: float = 60.0,
    ) -> httpx.Response:
        url = f"{self._base_url}{path}"
        owns = self._http_client is None
        client = self._http_client or httpx.Client(timeout=timeout)
        try:
            try:
                resp = client.post(url, json=payload, headers=self._headers(provider_request_id))
            except httpx.TimeoutException as exc:
                raise ProviderError("UPSTREAM_TIMEOUT", "上游模型调用超时。") from exc
            except httpx.HTTPError as exc:
                raise ProviderError(
                    "NETWORK_TRANSIENT",
                    f"网络异常：{type(exc).__name__}",
                ) from exc
            self._raise_for_http_error(resp)
            return resp
        finally:
            if owns:
                client.close()

    def split_episode_script(
        self,
        *,
        script_content: str,
        continuity_context: dict[str, Any],
        params: dict[str, Any],
    ) -> TextGenerationResult:
        started = time.perf_counter()
        system_prompt = (
            "你是资深AI漫剧分镜导演。请根据前情摘要、角色状态和当前剧本，"
            "输出严格 JSON：{\"shots\": [{\"order_index\": 1, \"title\": \"...\", "
            "\"narration_or_dialogue\": \"...\", \"emotion\": \"...\", \"visual_prompt\": \"...\", "
            "\"camera_movement\": \"zoom_in\", \"motion_mode\": \"ken_burns_2_5d\", "
            "\"duration_sec\": 4.0}], \"recap_summary\": {\"summary_text\": \"...\", "
            "\"key_events\": [], \"unresolved_hooks\": []}}。"
        )
        user_payload = json.dumps(
            {"continuity_context": continuity_context, "script_content": script_content},
            ensure_ascii=False,
        )
        resp = self._post_json(
            "/chat/completions",
            {
                "model": self.ctx.model_name,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_payload},
                ],
                "response_format": {"type": "json_object"},
                "temperature": float(params.get("temperature", 0.4)),
            },
        )
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        in_tok = int(usage.get("prompt_tokens", 0))
        out_tok = int(usage.get("completion_tokens", 0))
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ProviderError("PROVIDER_ERROR", "模型未返回合法 JSON 分镜结构。") from exc

        in_price = Decimal(str(self.ctx.unit_price_config.get("input_per_1k", "0.002")))
        out_price = Decimal(str(self.ctx.unit_price_config.get("output_per_1k", "0.006")))
        est_cost = (Decimal(in_tok) / Decimal(1000) * in_price) + (
            Decimal(out_tok) / Decimal(1000) * out_price
        )
        latency_ms = max(1, int((time.perf_counter() - started) * 1000))
        return TextGenerationResult(
            text=content,
            structured_json=parsed,
            input_tokens=in_tok,
            output_tokens=out_tok,
            latency_ms=latency_ms,
            estimated_cost_usd=est_cost.quantize(Decimal("0.000001")),
        )

    def generate_image(
        self,
        *,
        prompt: str,
        params: dict[str, Any],
        provider_request_id: str,
    ) -> MediaGenerationResult:
        started = time.perf_counter()
        resp = self._post_json(
            "/images/generations",
            {
                "model": self.ctx.model_name,
                "prompt": prompt,
                "size": str(params.get("size", "1024x1024")),
                "response_format": "b64_json",
            },
            provider_request_id=provider_request_id,
            timeout=90.0,
        )
        data = resp.json()
        b64_img = data["data"][0].get("b64_json")
        if not b64_img:
            raise ProviderError("PROVIDER_ERROR", "图像响应缺少 b64_json 字段。")
        raw = base64.b64decode(b64_img)
        latency_ms = max(1, int((time.perf_counter() - started) * 1000))
        cost = Decimal(str(self.ctx.unit_price_config.get("per_image", "0.040000")))
        return MediaGenerationResult(
            raw_bytes=raw,
            mime_type="image/png",
            filename="generated.png",
            latency_ms=latency_ms,
            estimated_cost_usd=cost,
            media_units=Decimal("1.0000"),
            metadata={"size": params.get("size", "1024x1024")},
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
        raise ProviderError(
            "UNSUPPORTED_CAPABILITY",
            "标准 OpenAI 兼容协议不支持图生视频 I2V，请使用专用视频厂商凭证或 Mock 凭证。",
        )

    def poll_video_job(self, *, external_job_id: str) -> ExternalJobPollResult:
        raise ProviderError(
            "UNSUPPORTED_CAPABILITY",
            "标准 OpenAI 兼容协议不支持图生视频轮询。",
        )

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
        resp = self._post_json(
            "/audio/speech",
            {
                "model": self.ctx.model_name,
                "voice": voice_id or str(params.get("voice", "alloy")),
                "input": text,
                "response_format": "mp3",
            },
            provider_request_id=provider_request_id,
            timeout=60.0,
        )
        latency_ms = max(1, int((time.perf_counter() - started) * 1000))
        cost = Decimal(str(self.ctx.unit_price_config.get("per_tts", "0.015000")))
        return MediaGenerationResult(
            raw_bytes=resp.content,
            mime_type="audio/mpeg",
            filename="tts_speech.mp3",
            latency_ms=latency_ms,
            estimated_cost_usd=cost,
            media_units=Decimal(str(max(1, len(text)))),
            metadata={"voice": voice_id or "alloy", "emotion": emotion},
        )

    def generate_bgm(
        self,
        *,
        prompt: str,
        duration_sec: float,
        params: dict[str, Any],
        provider_request_id: str,
    ) -> MediaGenerationResult:
        raise ProviderError(
            "UNSUPPORTED_CAPABILITY",
            "标准 OpenAI 兼容协议暂不支持 AI 音乐生成，请上传本地 BGM 或使用 Mock/音乐凭证。",
        )

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

import httpx
from sqlalchemy.orm import Session

from app.agent.tool_gateway import OPENAI_TOOL_DEFINITIONS, ToolCallOutcome, ToolGateway
from app.core.crypto import credential_aad, get_secret_cipher
from app.core.trace import get_trace_id, register_sensitive_secret
from app.db.models import AgentMessage, AgentThread, Episode, ModelCredential, UsageLedger
from app.providers.registry import resolve_user_credential


@dataclass(frozen=True, slots=True)
class AgentGuardrailConfig:
    max_steps: int = 10
    max_consecutive_tool_errors: int = 3
    duplicate_call_limit: int = 2
    turn_timeout_sec: float = 90.0
    max_turn_tokens: int = 32000


@dataclass(frozen=True, slots=True)
class PlannedToolCall:
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class PlannerDecision:
    final_text: str | None = None
    tool_calls: tuple[PlannedToolCall, ...] = ()
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True, slots=True)
class AgentTurnResult:
    thread_id: uuid.UUID
    trace_id: str
    assistant_message: str
    steps_executed: int
    guardrail_triggered: str | None
    created_proposal_ids: list[str]
    created_approval_ids: list[str]
    stream_events: list[dict[str, Any]]


class AgentPlanner(Protocol):
    def decide(
        self,
        *,
        user_input: str,
        step_index: int,
        history: list[dict[str, Any]],
    ) -> PlannerDecision: ...


class MockAgentPlanner:
    """Deterministic zero-cost local planner covering L0/L1/L2 flows and guardrail drills."""

    def decide(
        self,
        *,
        user_input: str,
        step_index: int,
        history: list[dict[str, Any]],
    ) -> PlannerDecision:
        text = user_input.strip()

        # Deterministic fault-injection directives for automated guardrail verification
        if "[SIMULATE_LOOP]" in text:
            return PlannerDecision(
                tool_calls=(PlannedToolCall("list_episode_shots", {}),),
                input_tokens=60,
                output_tokens=20,
            )
        if "[SIMULATE_ERROR_STREAK]" in text:
            return PlannerDecision(
                tool_calls=(
                    PlannedToolCall(
                        "propose_shots_diff",
                        {
                            "summary": f"bad attempt {step_index}",
                            "updates": [{"shot_id": str(uuid.uuid4()), "changes": {"title": "x"}}],
                        },
                    ),
                ),
                input_tokens=60,
                output_tokens=20,
            )
        if "[SIMULATE_MAX_STEPS]" in text:
            # Distinct non-repeating args each step so duplicate detector does not trigger first
            return PlannerDecision(
                tool_calls=(
                    PlannedToolCall(
                        "get_episode_overview" if step_index % 2 == 1 else "get_usage_summary",
                        {"nonce": step_index},
                    ),
                ),
                input_tokens=50,
                output_tokens=20,
            )

        tool_results = [m for m in history if m["role"] == "tool"]

        # Step 1: Read shots first whenever user mentions editing shots or generating batches
        wants_edit_shots = any(k in text for k in ("改", "优化", "调整", "暗黑", "雨夜", "diff"))
        wants_batch_img = any(k in text for k in ("生图", "出图", "画图"))
        wants_batch_vid = any(k in text for k in ("生视频", "图生视频", "i2v", "转视频"))
        wants_full_auto = "一条龙" in text or "全自动" in text
        wants_delete_asset = "删除资产" in text

        if wants_delete_asset:
            if not tool_results:
                m = re.search(
                    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
                    text,
                )
                asset_id = m.group(0) if m else str(uuid.uuid4())
                return PlannerDecision(
                    tool_calls=(PlannedToolCall("request_delete_asset", {"asset_id": asset_id}),),
                    input_tokens=80,
                    output_tokens=40,
                )
            return PlannerDecision(
                final_text="已提交跨项目资产删除审批卡片，请查看影响范围并决定是否批准。",
                input_tokens=80,
                output_tokens=40,
            )

        if not tool_results:
            return PlannerDecision(
                tool_calls=(PlannedToolCall("list_episode_shots", {}),),
                input_tokens=100,
                output_tokens=30,
            )

        shots_list: list[dict[str, Any]] = []
        for tr in tool_results:
            if tr["tool_name"] == "list_episode_shots" and tr["result"].get("ok"):
                shots_list = tr["result"].get("data", {}).get("shots") or []

        already_proposed = any(tr["tool_name"] == "propose_shots_diff" for tr in tool_results)
        already_requested_batch = any(
            tr["tool_name"] == "request_batch_generation" for tr in tool_results
        )

        if wants_edit_shots and not already_proposed and shots_list:
            updates = []
            for s in shots_list[:2]:
                old_prompt = s.get("visual_prompt") or s.get("title") or "anime scene"
                updates.append(
                    {
                        "shot_id": s["shot_id"],
                        "changes": {
                            "visual_prompt": f"{old_prompt}, dark rainy neon tension, cinematic",
                            "emotion": "intense",
                        },
                    }
                )
            return PlannerDecision(
                tool_calls=(
                    PlannedToolCall(
                        "propose_shots_diff",
                        {"summary": "按指令优化前两镜暗黑雨夜张力", "updates": updates},
                    ),
                ),
                input_tokens=150,
                output_tokens=80,
            )

        if (wants_batch_img or wants_batch_vid or wants_full_auto) and not already_requested_batch:
            run_type = (
                "full_auto_pipeline"
                if wants_full_auto
                else ("gen_videos" if wants_batch_vid else "gen_images")
            )
            return PlannerDecision(
                tool_calls=(
                    PlannedToolCall("request_batch_generation", {"run_type": run_type}),
                ),
                input_tokens=140,
                output_tokens=60,
            )

        parts: list[str] = [f"已读取本集共 {len(shots_list)} 个分镜。"]
        if already_proposed:
            parts.append("已生成结构化变更预览（Diff 提案），请在右侧卡片确认后点击「应用」。")
        if already_requested_batch:
            parts.append("高成本批量生成已拦截并生成人工审批卡片（含预估费用），请批准后执行。")
        return PlannerDecision(
            final_text=" ".join(parts),
            input_tokens=120,
            output_tokens=60,
        )


class OpenAICompatAgentPlanner:
    """Real OpenAI-compatible function-calling planner using user BYOK text credential."""

    def __init__(
        self,
        *,
        credential: ModelCredential,
        http_client: httpx.Client | None = None,
    ) -> None:
        cipher = get_secret_cipher()
        self._api_key = cipher.decrypt(
            credential.encrypted_api_key,
            aad=credential_aad(str(credential.user_id)),
        )
        register_sensitive_secret(self._api_key)
        self._base_url = (credential.base_url or "https://api.openai.com/v1").rstrip("/")
        self._model_name = credential.model_name
        self._http_client = http_client

    def decide(
        self,
        *,
        user_input: str,
        step_index: int,
        history: list[dict[str, Any]],
    ) -> PlannerDecision:
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    "你是 AI 漫剧创作助手的右侧副驾驶。你必须通过提供的工具读取或提案修改分镜；"
                    "修改剧本/分镜时只调用 propose_* 工具产出 Diff 预览；"
                    "发起批量生图/生视频/全自动一条龙或删除资产时必须调用 "
                    "request_* 工具申请人工审批。"
                ),
            },
            {"role": "user", "content": user_input},
        ]
        for h in history:
            if h["role"] == "tool":
                messages.append(
                    {
                        "role": "assistant",
                        "content": f"[工具调用 {h['tool_name']}] 结果: "
                        f"{json.dumps(h['result'], ensure_ascii=False)}",
                    }
                )

        owns = self._http_client is None
        client = self._http_client or httpx.Client(timeout=45.0)
        try:
            resp = client.post(
                f"{self._base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self._model_name,
                    "messages": messages,
                    "tools": OPENAI_TOOL_DEFINITIONS,
                    "tool_choice": "auto",
                    "temperature": 0.3,
                },
            )
            resp.raise_for_status()
            data = resp.json()
        finally:
            if owns:
                client.close()

        msg = data["choices"][0]["message"]
        usage = data.get("usage") or {}
        in_tok = int(usage.get("prompt_tokens", 0))
        out_tok = int(usage.get("completion_tokens", 0))

        raw_calls = msg.get("tool_calls") or []
        if raw_calls:
            planned: list[PlannedToolCall] = []
            for tc in raw_calls:
                fn = tc.get("function") or {}
                raw_args = fn.get("arguments") or "{}"
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                planned.append(PlannedToolCall(name=str(fn["name"]), arguments=parsed_args))
            return PlannerDecision(
                tool_calls=tuple(planned),
                input_tokens=in_tok,
                output_tokens=out_tok,
            )
        return PlannerDecision(
            final_text=str(msg.get("content") or "已完成处理。"),
            input_tokens=in_tok,
            output_tokens=out_tok,
        )


def _call_fingerprint(tool_name: str, args: dict[str, Any]) -> str:
    canonical = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(f"{tool_name}:{canonical}".encode()).hexdigest()


def run_agent_turn(
    db: Session,
    *,
    thread: AgentThread,
    episode: Episode,
    user_input: str,
    credential_id: uuid.UUID | None = None,
    guardrails: AgentGuardrailConfig | None = None,
    planner_override: AgentPlanner | None = None,
) -> AgentTurnResult:
    """Execute one guardrail-protected Agent turn with full message persistence."""
    cfg = guardrails or AgentGuardrailConfig()
    trace_id = get_trace_id()
    started = time.perf_counter()

    # Resolve planner (Mock by default or OpenAI-compat if user selected a real text credential)
    cred: ModelCredential | None = None
    if planner_override is not None:
        planner: AgentPlanner = planner_override
    else:
        cred = resolve_user_credential(
            db,
            user_id=thread.user_id,
            capability="text",
            credential_id=credential_id,
        )
        if cred is not None and cred.provider == "openai_compat":
            planner = OpenAICompatAgentPlanner(credential=cred)
        else:
            planner = MockAgentPlanner()

    gateway = ToolGateway(db, user_id=thread.user_id, episode=episode, thread_id=thread.id)

    db.add(
        AgentMessage(
            thread_id=thread.id,
            user_id=thread.user_id,
            trace_id=trace_id,
            role="user",
            content=user_input,
            step_index=0,
        )
    )
    db.commit()

    history: list[dict[str, Any]] = []
    call_counts: dict[str, int] = {}
    consecutive_errors = 0
    total_tokens = 0
    steps_executed = 0
    guardrail_triggered: str | None = None
    final_reply = ""
    created_proposals: list[str] = []
    created_approvals: list[str] = []
    stream_events: list[dict[str, Any]] = []

    for step_idx in range(1, cfg.max_steps + 1):
        elapsed = time.perf_counter() - started
        if elapsed > cfg.turn_timeout_sec:
            guardrail_triggered = "TURN_TIMEOUT"
            final_reply = (
                f"本轮 Agent 执行已超过超时护栏（{cfg.turn_timeout_sec:.0f}s），"
                "已安全停手并保留当前上下文。"
            )
            stream_events.append(
                {"event": "guardrail_triggered", "data": {"reason": guardrail_triggered}}
            )
            break

        if total_tokens >= cfg.max_turn_tokens:
            guardrail_triggered = "TOKEN_LIMIT_EXCEEDED"
            final_reply = (
                f"本轮对话已达到单轮 Token 护栏上限（{cfg.max_turn_tokens}），已自动熔断停手。"
            )
            stream_events.append(
                {"event": "guardrail_triggered", "data": {"reason": guardrail_triggered}}
            )
            break

        steps_executed = step_idx
        stream_events.append({"event": "step_thinking", "data": {"step": step_idx}})

        decision = planner.decide(
            user_input=user_input,
            step_index=step_idx,
            history=history,
        )
        total_tokens += decision.input_tokens + decision.output_tokens

        if decision.final_text is not None and not decision.tool_calls:
            final_reply = decision.final_text
            break

        stop_turn = False
        for tc in decision.tool_calls:
            fp = _call_fingerprint(tc.name, tc.arguments)
            call_counts[fp] = call_counts.get(fp, 0) + 1
            if call_counts[fp] >= cfg.duplicate_call_limit:
                guardrail_triggered = "LOOP_DETECTED"
                final_reply = (
                    f"检测到 Agent 在本轮重复调用相同工具与参数（{tc.name}），"
                    "防死循环护栏已强制刹车并交还控制权。"
                )
                stream_events.append(
                    {
                        "event": "guardrail_triggered",
                        "data": {"reason": guardrail_triggered, "tool_name": tc.name},
                    }
                )
                stop_turn = True
                break

            stream_events.append(
                {
                    "event": "tool_call",
                    "data": {"step": step_idx, "tool_name": tc.name, "arguments": tc.arguments},
                }
            )

            outcome: ToolCallOutcome = gateway.execute(tc.name, tc.arguments)
            result_dict: dict[str, Any] = {
                "ok": outcome.ok,
                "risk_level": outcome.risk_level,
                "data": outcome.data,
                "error_code": outcome.error_code,
                "error_message": outcome.error_message,
            }
            history.append({"role": "tool", "tool_name": tc.name, "result": result_dict})

            db.add(
                AgentMessage(
                    thread_id=thread.id,
                    user_id=thread.user_id,
                    trace_id=trace_id,
                    role="tool",
                    content=outcome.error_message or f"Tool {tc.name} executed",
                    tool_name=tc.name,
                    tool_args_json=tc.arguments,
                    tool_result_json=result_dict,
                    step_index=step_idx,
                )
            )
            db.commit()

            stream_events.append(
                {
                    "event": "tool_result",
                    "data": {"step": step_idx, "tool_name": tc.name, "result": result_dict},
                }
            )

            if outcome.created_proposal_id:
                created_proposals.append(outcome.created_proposal_id)
                stream_events.append(
                    {"event": "proposal_card", "data": outcome.data}
                )
            if outcome.created_approval_id:
                created_approvals.append(outcome.created_approval_id)
                stream_events.append(
                    {"event": "approval_card", "data": outcome.data}
                )

            if not outcome.ok:
                consecutive_errors += 1
                if consecutive_errors >= cfg.max_consecutive_tool_errors:
                    guardrail_triggered = "CONSECUTIVE_ERROR_STOP"
                    final_reply = (
                        f"工具连续失败已达 {consecutive_errors} 次（最近错误："
                        f"{outcome.error_message}），已触发熔断并向你汇报。"
                    )
                    stream_events.append(
                        {
                            "event": "guardrail_triggered",
                            "data": {
                                "reason": guardrail_triggered,
                                "consecutive_errors": consecutive_errors,
                            },
                        }
                    )
                    stop_turn = True
                    break
            else:
                consecutive_errors = 0

        if stop_turn:
            break
    else:
        # Exhausted max_steps without producing final_text
        if not final_reply:
            guardrail_triggered = "MAX_STEPS_REACHED"
            final_reply = (
                f"本轮 Agent 已达到最大推理/工具调用步数上限（{cfg.max_steps} 步），"
                "已安全中止执行，避免无限循环。"
            )
            stream_events.append(
                {"event": "guardrail_triggered", "data": {"reason": guardrail_triggered}}
            )

    latency_ms = max(1, int((time.perf_counter() - started) * 1000))
    db.add(
        AgentMessage(
            thread_id=thread.id,
            user_id=thread.user_id,
            trace_id=trace_id,
            role="assistant",
            content=final_reply,
            step_index=steps_executed,
            guardrail_event=guardrail_triggered,
        )
    )
    db.add(
        UsageLedger(
            trace_id=trace_id,
            user_id=thread.user_id,
            series_id=episode.series_id,
            episode_id=episode.id,
            credential_id=cred.id if cred else None,
            trigger_source="agent_tool",
            provider=cred.provider if cred else "mock",
            model_name=cred.model_name if cred else "mock-agent",
            capability="text",
            input_tokens=total_tokens,
            output_tokens=0,
            media_units=Decimal("1.0000"),
            latency_ms=latency_ms,
            estimated_cost_usd=Decimal("0.000000"),
            status="succeeded",
        )
    )
    db.commit()

    stream_events.append(
        {
            "event": "assistant_done",
            "data": {
                "assistant_message": final_reply,
                "steps_executed": steps_executed,
                "guardrail_triggered": guardrail_triggered,
                "created_proposal_ids": created_proposals,
                "created_approval_ids": created_approvals,
            },
        }
    )

    return AgentTurnResult(
        thread_id=thread.id,
        trace_id=trace_id,
        assistant_message=final_reply,
        steps_executed=steps_executed,
        guardrail_triggered=guardrail_triggered,
        created_proposal_ids=created_proposals,
        created_approval_ids=created_approvals,
        stream_events=stream_events,
    )

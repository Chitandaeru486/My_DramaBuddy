from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.agent.orchestrator import (
    AgentGuardrailConfig,
    PlannedToolCall,
    PlannerDecision,
    run_agent_turn,
)
from app.db.models import AgentThread, Episode
from app.providers.mock_provider import MOCK_STATE
from app.services.event_bus import EVENT_BUS
from tests.conftest import register_and_get_headers


@pytest.fixture(autouse=True)
def _reset_state() -> None:
    MOCK_STATE.reset()
    EVENT_BUS.clear_recent()


def _create_episode_context(client: TestClient, headers: dict[str, str]) -> tuple[dict, dict, list]:
    series = client.post(
        "/api/v1/series",
        headers=headers,
        json={"title": "夜行漫剧"},
    ).json()
    ep = client.post(
        f"/api/v1/series/{series['id']}/episodes",
        headers=headers,
        json={"title": "第1集 暗夜伏击", "script_content": "雨夜街头，刀光闪过。"},
    ).json()
    shots = [
        client.post(
            f"/api/v1/episodes/{ep['id']}/shots",
            headers=headers,
            json={
                "title": f"第{i}镜",
                "narration_or_dialogue": f"台词 {i}",
                "visual_prompt": f"original prompt {i}",
                "motion_mode": "i2v" if i == 1 else "ken_burns_2_5d",
            },
        ).json()
        for i in range(1, 4)
    ]
    return series, ep, shots


def test_agent_diff_proposal_optimistic_lock_apply_and_hitl_approval_flow(
    client: TestClient,
) -> None:
    headers_a, _ = register_and_get_headers(client, email="agent_a@example.com", username="agA")
    headers_b, _ = register_and_get_headers(client, email="agent_b@example.com", username="agB")
    _, ep, shots = _create_episode_context(client, headers_a)

    thread = client.post(
        f"/api/v1/episodes/{ep['id']}/agent/threads",
        headers=headers_a,
        json={"title": "第1集副驾驶"},
    ).json()

    # Cross-user isolation on thread
    assert (
        client.post(
            f"/api/v1/agent/threads/{thread['id']}/chat",
            headers=headers_b,
            json={"message": "窃取分镜"},
        ).status_code
        == 404
    )

    # User asks Agent to refine shots AND trigger batch image generation
    chat_resp = client.post(
        f"/api/v1/agent/threads/{thread['id']}/chat",
        headers=headers_a,
        json={"message": "请帮我把前两镜改暗黑雨夜风格，并批量生图"},
    )
    assert chat_resp.status_code == 200, chat_resp.text
    chat = chat_resp.json()
    assert chat["guardrail_triggered"] is None
    assert len(chat["created_proposal_ids"]) == 1
    assert len(chat["created_approval_ids"]) == 1

    # CRITICAL INVARIANT 1: Live shots table MUST STILL BE UNMODIFIED before clicking Apply!
    shot1_before = client.get(f"/api/v1/shots/{shots[0]['id']}", headers=headers_a).json()
    assert shot1_before["visual_prompt"] == "original prompt 1"
    assert shot1_before["version"] == 1

    # CRITICAL INVARIANT 2: No BatchRun executed before HITL approval!
    assert client.get(f"/api/v1/episodes/{ep['id']}/batches", headers=headers_a).json() == []

    # Check proposal Diff structure
    prop_id = chat["created_proposal_ids"][0]
    prop = client.get(f"/api/v1/proposals/{prop_id}", headers=headers_a).json()
    assert prop["status"] == "PENDING"
    assert len(prop["diff_payload_json"]) == 2
    assert prop["diff_payload_json"][0]["fields"][0]["before"] == "original prompt 1"
    assert "dark rainy neon" in prop["diff_payload_json"][0]["fields"][0]["after"]

    # Cross-user cannot read or apply proposal
    assert client.get(f"/api/v1/proposals/{prop_id}", headers=headers_b).status_code == 404
    assert client.post(f"/api/v1/proposals/{prop_id}/apply", headers=headers_b).status_code == 404

    # Simulate concurrent manual edit on Shot 1 -> applying stale proposal MUST return 409 CONFLICT
    client.patch(
        f"/api/v1/shots/{shots[0]['id']}",
        headers=headers_a,
        json={"title": "用户刚手动精修过"},
    )
    conflict_resp = client.post(f"/api/v1/proposals/{prop_id}/apply", headers=headers_a)
    assert conflict_resp.status_code == 409
    assert conflict_resp.json()["detail"]["code"] == "OPTIMISTIC_LOCK_CONFLICT"
    prop_after_conflict = client.get(f"/api/v1/proposals/{prop_id}", headers=headers_a).json()
    assert prop_after_conflict["status"] == "CONFLICT"

    # Generate a fresh proposal on latest versions and APPLY it cleanly!
    chat2 = client.post(
        f"/api/v1/agent/threads/{thread['id']}/chat",
        headers=headers_a,
        json={"message": "重新优化暗黑雨夜分镜"},
    ).json()
    prop2_id = chat2["created_proposal_ids"][0]
    prop2 = client.get(f"/api/v1/proposals/{prop2_id}", headers=headers_a).json()
    assert prop2["has_user_edited_overwrite"] is True

    applied = client.post(f"/api/v1/proposals/{prop2_id}/apply", headers=headers_a)
    assert applied.status_code == 200, applied.text
    assert applied.json()["status"] == "APPLIED"

    shot1_after = client.get(f"/api/v1/shots/{shots[0]['id']}", headers=headers_a).json()
    assert "dark rainy neon" in shot1_after["visual_prompt"]
    revs = client.get(f"/api/v1/shots/{shots[0]['id']}/revisions", headers=headers_a).json()
    assert revs[0]["change_source"] == "agent_proposal"

    # Check HITL Approval card: reject first, verify nothing executed; then request & approve!
    appr_id = chat["created_approval_ids"][0]
    appr = client.get(f"/api/v1/approvals/{appr_id}", headers=headers_a).json()
    assert appr["status"] == "PENDING"
    assert appr["risk_level"] == "L2"
    assert float(appr["estimated_cost_usd"]) == pytest.approx(0.12)

    rejected = client.post(
        f"/api/v1/approvals/{appr_id}/decide",
        headers=headers_a,
        json={"approve": False, "decision_note": "先不画，等我改台词"},
    ).json()
    assert rejected["status"] == "REJECTED"
    assert client.get(f"/api/v1/episodes/{ep['id']}/batches", headers=headers_a).json() == []

    # Request again & approve with inline execution
    chat3 = client.post(
        f"/api/v1/agent/threads/{thread['id']}/chat",
        headers=headers_a,
        json={"message": "现在批量生图吧"},
    ).json()
    appr2_id = chat3["created_approval_ids"][0]
    executed = client.post(
        f"/api/v1/approvals/{appr2_id}/decide",
        headers=headers_a,
        json={"approve": True, "decision_note": "同意生图", "execute_inline": True},
    ).json()
    assert executed["status"] == "EXECUTED"
    assert executed["executed_result_json"]["batch_status"] == "COMPLETED"
    assert len(client.get(f"/api/v1/episodes/{ep['id']}/batches", headers=headers_a).json()) == 1


def test_agent_destructive_referenced_asset_delete_requires_hitl_approval(
    client: TestClient,
) -> None:
    headers, _ = register_and_get_headers(client, email="asset_hitl@example.com", username="ah")
    series, ep, _ = _create_episode_context(client, headers)

    hero = client.post(
        "/api/v1/assets",
        headers=headers,
        json={"asset_type": "character", "name": "主角阿夜"},
    ).json()
    client.post(
        f"/api/v1/assets/{hero['id']}/references",
        headers=headers,
        json={"series_id": series["id"], "usage_role": "character"},
    )

    thread = client.post(f"/api/v1/episodes/{ep['id']}/agent/threads", headers=headers).json()
    chat = client.post(
        f"/api/v1/agent/threads/{thread['id']}/chat",
        headers=headers,
        json={"message": f"帮我删除资产 {hero['id']}"},
    ).json()
    assert len(chat["created_approval_ids"]) == 1

    # Asset MUST still exist prior to approval
    assert client.get(f"/api/v1/assets/{hero['id']}", headers=headers).status_code == 200

    appr_id = chat["created_approval_ids"][0]
    appr = client.get(f"/api/v1/approvals/{appr_id}", headers=headers).json()
    assert appr["action_type"] == "delete_referenced_asset"
    assert appr["impact_summary_json"]["reference_count"] == 1

    decided = client.post(
        f"/api/v1/approvals/{appr_id}/decide",
        headers=headers,
        json={"approve": True},
    ).json()
    assert decided["status"] == "EXECUTED"
    assert decided["executed_result_json"]["removed_references"] == 1
    assert client.get(f"/api/v1/assets/{hero['id']}", headers=headers).status_code == 404


def test_agent_four_anti_loop_guardrails_and_sse_streaming(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
) -> None:
    headers, _ = register_and_get_headers(client, email="guard@example.com", username="guard")
    _, ep, _ = _create_episode_context(client, headers)
    thread = client.post(f"/api/v1/episodes/{ep['id']}/agent/threads", headers=headers).json()

    # 1. Duplicate tool+args loop detection
    loop_res = client.post(
        f"/api/v1/agent/threads/{thread['id']}/chat",
        headers=headers,
        json={"message": "[SIMULATE_LOOP] 死循环测试"},
    ).json()
    assert loop_res["guardrail_triggered"] == "LOOP_DETECTED"
    assert loop_res["steps_executed"] == 2

    # 2. Consecutive tool errors stop
    err_res = client.post(
        f"/api/v1/agent/threads/{thread['id']}/chat",
        headers=headers,
        json={"message": "[SIMULATE_ERROR_STREAK] 连续失败测试", "max_consecutive_tool_errors": 3},
    ).json()
    assert err_res["guardrail_triggered"] == "CONSECUTIVE_ERROR_STOP"
    assert err_res["steps_executed"] == 3

    # 3. Max steps cap
    max_res = client.post(
        f"/api/v1/agent/threads/{thread['id']}/chat",
        headers=headers,
        json={"message": "[SIMULATE_MAX_STEPS] 步数封顶测试", "max_steps": 4},
    ).json()
    assert max_res["guardrail_triggered"] == "MAX_STEPS_REACHED"
    assert max_res["steps_executed"] == 4

    # 4. Token budget guardrail inside orchestrator
    class _GreedyTokenPlanner:
        def decide(
            self,
            *,
            user_input: str,
            step_index: int,
            history: list[dict],
        ) -> PlannerDecision:
            return PlannerDecision(
                tool_calls=(PlannedToolCall("get_episode_overview", {"n": step_index}),),
                input_tokens=800,
                output_tokens=400,
            )

    with db_session_factory() as db:
        t_row = db.get(AgentThread, uuid.UUID(thread["id"]))
        ep_row = db.get(Episode, uuid.UUID(ep["id"]))
        assert t_row is not None and ep_row is not None
        tok_out = run_agent_turn(
            db,
            thread=t_row,
            episode=ep_row,
            user_input="耗尽单轮Token测试",
            guardrails=AgentGuardrailConfig(max_turn_tokens=1000, max_steps=10),
            planner_override=_GreedyTokenPlanner(),
        )
        assert tok_out.guardrail_triggered == "TOKEN_LIMIT_EXCEEDED"

    # 5. SSE streaming chat endpoint & persisted message audit history
    stream_resp = client.post(
        f"/api/v1/agent/threads/{thread['id']}/chat/stream",
        headers=headers,
        json={"message": "查看当前分镜并改暗黑风格"},
    )
    assert stream_resp.status_code == 200
    assert "text/event-stream" in stream_resp.headers["content-type"]
    assert "event: proposal_card" in stream_resp.text
    assert "event: assistant_done" in stream_resp.text

    msgs = client.get(f"/api/v1/agent/threads/{thread['id']}/messages", headers=headers).json()
    assert len(msgs) >= 6
    assert any(m["guardrail_event"] == "LOOP_DETECTED" for m in msgs)
    assert any(m["guardrail_event"] == "CONSECUTIVE_ERROR_STOP" for m in msgs)
    assert any(m["guardrail_event"] == "MAX_STEPS_REACHED" for m in msgs)


def test_deepseek_openai_compat_parallel_tool_calls_create_shots_and_error_handling(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
) -> None:
    import json

    import httpx

    from app.agent.orchestrator import OpenAICompatAgentPlanner
    from app.db.models import ModelCredential

    headers, _ = register_and_get_headers(client, email="deepseek@example.com", username="ds")
    _, ep, _ = _create_episode_context(client, headers)
    thread = client.post(f"/api/v1/episodes/{ep['id']}/agent/threads", headers=headers).json()

    cred = client.post(
        "/api/v1/credentials",
        headers=headers,
        json={
            "name": "DeepSeek Text",
            "provider": "openai_compat",
            "capability": "text",
            "model_name": "deepseek-chat",
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-deepseek-test-key-1234",
            "is_default": True,
        },
    ).json()

    seen_requests: list[dict] = []

    def _deepseek_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append(body)
        step = len(seen_requests)

        if step == 1:
            # Step 1: DeepSeek emits 2 parallel tool calls (just like live production!)
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_ds_1",
                                        "type": "function",
                                        "function": {
                                            "name": "get_episode_overview",
                                            "arguments": "{}",
                                        },
                                    },
                                    {
                                        "id": "call_ds_2",
                                        "type": "function",
                                        "function": {
                                            "name": "list_episode_shots",
                                            "arguments": "{}",
                                        },
                                    },
                                ],
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 40},
                },
            )

        if step == 2:
            # Verify STRICT DeepSeek/OpenAI tool-call history: NO consecutive assistant messages!
            msgs = body["messages"]
            roles = [m["role"] for m in msgs]
            assert roles == ["system", "user", "assistant", "tool", "tool"], roles
            assert msgs[3]["tool_call_id"] == "call_ds_1"
            assert msgs[4]["tool_call_id"] == "call_ds_2"

            new_shots_args = json.dumps(
                {
                    "summary": "新增2个神人反转剧情分镜",
                    "shots": [
                        {
                            "title": "反转登场",
                            "narration_or_dialogue": "原来老板竟是我自己！",
                            "visual_prompt": "anime shock close-up",
                            "motion_mode": "i2v",
                            "duration_sec": 3.0,
                        },
                        {
                            "title": "全场石化",
                            "narration_or_dialogue": "众人下巴掉在地上。",
                            "visual_prompt": "comedic anime freeze",
                            "motion_mode": "ken_burns_2_5d",
                            "duration_sec": 2.5,
                        },
                    ],
                },
                ensure_ascii=False,
            )
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_ds_3",
                                        "type": "function",
                                        "function": {
                                            "name": "propose_create_shots",
                                            "arguments": new_shots_args,
                                        },
                                    }
                                ],
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 220, "completion_tokens": 90},
                },
            )

        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "已为你生成 2 个新增分镜的 Diff 预览卡片，请点击应用写入。",
                        }
                    }
                ],
                "usage": {"prompt_tokens": 300, "completion_tokens": 30},
            },
        )

    with db_session_factory() as db:
        t_row = db.get(AgentThread, uuid.UUID(thread["id"]))
        ep_row = db.get(Episode, uuid.UUID(ep["id"]))
        c_row = db.get(ModelCredential, uuid.UUID(cred["id"]))
        assert t_row and ep_row and c_row

        with httpx.Client(transport=httpx.MockTransport(_deepseek_handler)) as mock_http:
            planner = OpenAICompatAgentPlanner(credential=c_row, http_client=mock_http)
            res = run_agent_turn(
                db,
                thread=t_row,
                episode=ep_row,
                user_input="创建神人剧情分镜",
                planner_override=planner,
            )

        assert res.guardrail_triggered is None
        assert len(res.created_proposal_ids) == 1
        assert "Diff 预览卡片" in res.assistant_message

    # Apply the new-shots proposal and verify live shots count increased from 3 -> 5
    prop_id = res.created_proposal_ids[0]
    apply_resp = client.post(f"/api/v1/proposals/{prop_id}/apply", headers=headers)
    assert apply_resp.status_code == 200, apply_resp.text
    shots_after = client.get(f"/api/v1/episodes/{ep['id']}/shots", headers=headers).json()
    assert len(shots_after) == 5
    assert shots_after[-2]["title"] == "反转登场"
    assert shots_after[-1]["title"] == "全场石化"

    # Verify upstream HTTP 400 surfaces cleanly instead of crashing HTTP 500
    def _error_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "Model Not Exist: bad-model"}})

    with db_session_factory() as db:
        t_row = db.get(AgentThread, uuid.UUID(thread["id"]))
        ep_row = db.get(Episode, uuid.UUID(ep["id"]))
        c_row = db.get(ModelCredential, uuid.UUID(cred["id"]))
        assert t_row and ep_row and c_row
        with httpx.Client(transport=httpx.MockTransport(_error_handler)) as mock_http:
            planner = OpenAICompatAgentPlanner(credential=c_row, http_client=mock_http)
            err_res = run_agent_turn(
                db,
                thread=t_row,
                episode=ep_row,
                user_input="测试报错提示",
                planner_override=planner,
            )
        assert err_res.guardrail_triggered == "LLM_PROVIDER_ERROR"
        assert "Model Not Exist" in err_res.assistant_message

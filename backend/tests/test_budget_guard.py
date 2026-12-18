from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import AsyncTask, Episode
from app.providers.mock_provider import MOCK_STATE
from app.services.event_bus import EVENT_BUS
from app.services.storage import LocalDiskStorageBackend
from app.services.task_engine import create_batch_run, execute_async_task_step
from tests.conftest import register_and_get_headers


@pytest.fixture(autouse=True)
def _reset_state() -> None:
    MOCK_STATE.reset()
    EVENT_BUS.clear_recent()


def _setup_episode_with_shots(
    client: TestClient,
    headers: dict[str, str],
    *,
    count: int = 5,
    motion_mode: str = "ken_burns_2_5d",
) -> tuple[dict, list[dict]]:
    series = client.post(
        "/api/v1/series",
        headers=headers,
        json={"title": "预算测试漫剧"},
    ).json()
    ep = client.post(
        f"/api/v1/series/{series['id']}/episodes",
        headers=headers,
        json={"title": "第1集 预算护栏"},
    ).json()
    shots = [
        client.post(
            f"/api/v1/episodes/{ep['id']}/shots",
            headers=headers,
            json={
                "title": f"第{i}镜",
                "visual_prompt": f"anime scene {i}",
                "motion_mode": motion_mode,
                "duration_sec": 1.2,
            },
        ).json()
        for i in range(1, count + 1)
    ]
    return ep, shots


def test_tier1_batch_budget_pause_and_resume_without_rerunning_completed_shots(
    client: TestClient,
) -> None:
    headers, user = register_and_get_headers(client, email="tier1@example.com", username="t1")
    ep, shots = _setup_episode_with_shots(client, headers, count=5)

    # Mock image costs $0.04 each; budget_limit_usd = $0.12 allows EXACTLY 3 shots!
    start_resp = client.post(
        f"/api/v1/episodes/{ep['id']}/batches",
        headers=headers,
        json={
            "run_type": "gen_images",
            "budget_limit_usd": "0.120000",
            "execute_inline": True,
        },
    )
    assert start_resp.status_code == 202, start_resp.text
    batch = start_resp.json()
    assert batch["status"] == "PAUSED_BUDGET_EXCEEDED"
    assert batch["succeeded_items"] == 3
    assert batch["pause_detail_json"]["trigger_level"] == "batch_limit"
    assert batch["pause_detail_json"]["paused_items"] == 2
    assert float(batch["budget_spent_usd"]) == pytest.approx(0.12)

    statuses = [t["status"] for t in batch["tasks"]]
    assert statuses.count("SUCCEEDED") == 3
    assert statuses.count("PAUSED_BUDGET") == 2

    # Verify budget_exceeded_paused SSE event was broadcast
    recent = EVENT_BUS.get_recent_events(user_id=user["id"], episode_id=ep["id"])
    assert any(e["event"] == "budget_exceeded_paused" for e in recent)

    # Already-completed 3 shots keep their generated images!
    selected_count = sum(
        1
        for s in shots
        if client.get(f"/api/v1/shots/{s['id']}", headers=headers).json()[
            "selected_image_candidate_id"
        ]
        is not None
    )
    assert selected_count == 3

    # User tops up batch budget by $0.10 and clicks Resume -> ONLY remaining 2 shots run!
    resume_resp = client.post(
        f"/api/v1/batches/{batch['id']}/resume-budget",
        headers=headers,
        json={"extra_batch_budget_usd": "0.100000", "execute_inline": True},
    )
    assert resume_resp.status_code == 200, resume_resp.text
    resumed = resume_resp.json()
    assert resumed["status"] == "COMPLETED"
    assert resumed["succeeded_items"] == 5
    assert resumed["pause_detail_json"] == {}
    assert float(resumed["budget_spent_usd"]) == pytest.approx(0.20)
    # Every single shot executed EXACTLY ONCE (no re-work of shots 1-3!)
    assert all(t["attempt_count"] == 1 for t in resumed["tasks"])


def test_tier2_global_daily_budget_pause_and_same_day_topup_resume(
    client: TestClient,
) -> None:
    headers, _ = register_and_get_headers(client, email="tier2@example.com", username="t2")
    ep, _ = _setup_episode_with_shots(client, headers, count=4)

    # Set global daily limit to $0.08 (2 images max), while batch limit is high ($5.00)
    put_pol = client.put(
        "/api/v1/budget-policy",
        headers=headers,
        json={
            "default_batch_limit_usd": "5.000000",
            "daily_limit_usd": "0.080000",
            "monthly_limit_usd": "100.000000",
            "currency": "USD",
        },
    )
    assert put_pol.status_code == 200

    batch = client.post(
        f"/api/v1/episodes/{ep['id']}/batches",
        headers=headers,
        json={"run_type": "gen_images", "execute_inline": True},
    ).json()
    assert batch["status"] == "PAUSED_BUDGET_EXCEEDED"
    assert batch["succeeded_items"] == 2
    assert batch["pause_detail_json"]["trigger_level"] == "daily_limit"

    # Top up same-day global budget by $0.12 and resume
    resumed = client.post(
        f"/api/v1/batches/{batch['id']}/resume-budget",
        headers=headers,
        json={"extra_daily_budget_usd": "0.120000", "execute_inline": True},
    ).json()
    assert resumed["status"] == "COMPLETED"
    assert resumed["succeeded_items"] == 4
    assert all(t["attempt_count"] == 1 for t in resumed["tasks"])


def test_already_submitted_external_job_polling_never_blocked_by_budget(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    storage_backend: LocalDiskStorageBackend,
) -> None:
    headers, user = register_and_get_headers(client, email="paidpoll@example.com", username="pp")
    ep, _ = _setup_episode_with_shots(client, headers, count=1, motion_mode="i2v")

    with db_session_factory() as db:
        ep_row = db.get(Episode, uuid.UUID(ep["id"]))
        assert ep_row is not None
        batch, queued_ids = create_batch_run(
            db,
            user_id=uuid.UUID(user["id"]),
            episode=ep_row,
            run_type="gen_videos",
            params={"async_polls_required": 1},
            budget_limit_usd=Decimal("0.300000"),
        )
        task_id = queued_ids[0]

    # Step 1: Submit succeeds and gets external_job_id
    out1 = execute_async_task_step(
        session_factory=db_session_factory,
        task_id=task_id,
        worker_id="w1",
        storage=storage_backend,
    )
    assert out1.status == "POLLING"

    # Now slash user's daily budget to $0.001 — polling the ALREADY PAID external job MUST succeed!
    client.put(
        "/api/v1/budget-policy",
        headers=headers,
        json={
            "default_batch_limit_usd": "0.001000",
            "daily_limit_usd": "0.001000",
            "monthly_limit_usd": "0.001000",
            "currency": "USD",
        },
    )
    out2 = execute_async_task_step(
        session_factory=db_session_factory,
        task_id=task_id,
        worker_id="w1",
        storage=storage_backend,
    )
    assert out2.status == "SUCCEEDED"

    with db_session_factory() as db:
        t = db.get(AsyncTask, task_id)
        assert t is not None and t.status == "SUCCEEDED"

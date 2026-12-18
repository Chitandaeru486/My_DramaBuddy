from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.db.base import utcnow
from app.db.models import AsyncTask, Episode, GenerationCandidate
from app.providers.mock_provider import MOCK_STATE
from app.services.event_bus import EVENT_BUS
from app.services.storage import LocalDiskStorageBackend
from app.services.task_engine import (
    create_batch_run,
    execute_async_task_step,
    reap_expired_leases,
)
from tests.conftest import register_and_get_headers


@pytest.fixture(autouse=True)
def _reset_mock_and_events() -> None:
    MOCK_STATE.reset()
    EVENT_BUS.clear_recent()


def _create_series_episode_shots(
    client: TestClient,
    headers: dict[str, str],
    *,
    shot_configs: list[dict] | None = None,
    script_content: str = "暴雨夜，少年在古庙拾起断剑。\n黑衣杀手破门而入，剑气横扫大殿。",
) -> tuple[dict, dict, list[dict]]:
    series = client.post(
        "/api/v1/series",
        headers=headers,
        json={"title": "龙渊漫剧", "visual_style_preset": "anime cinematic"},
    ).json()
    ep = client.post(
        f"/api/v1/series/{series['id']}/episodes",
        headers=headers,
        json={"title": "第1集 断剑重燃", "script_content": script_content},
    ).json()
    shots: list[dict] = []
    for cfg in shot_configs or []:
        s = client.post(
            f"/api/v1/episodes/{ep['id']}/shots",
            headers=headers,
            json=cfg,
        ).json()
        shots.append(s)
    return series, ep, shots


def test_queue_redelivery_idempotency_and_client_request_dedup(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    storage_backend: LocalDiskStorageBackend,
) -> None:
    headers, _ = register_and_get_headers(client, email="idem@example.com", username="idem")
    _, ep, shots = _create_series_episode_shots(
        client,
        headers,
        shot_configs=[
            {
                "title": "第1镜 I2V",
                "visual_prompt": "hero drawing glowing sword",
                "motion_mode": "i2v",
                "duration_sec": 1.2,
            }
        ],
    )

    # Duplicate client_request_id must return same batch without spawning duplicate tasks
    r1 = client.post(
        f"/api/v1/episodes/{ep['id']}/batches",
        headers=headers,
        json={
            "run_type": "gen_videos",
            "client_request_id": "click-dedup-001",
            "params": {"async_polls_required": 1},
            "execute_inline": True,
        },
    )
    assert r1.status_code == 202, r1.text
    b1 = r1.json()
    assert b1["status"] == "COMPLETED"
    task_id = uuid.UUID(b1["tasks"][0]["id"])

    r2 = client.post(
        f"/api/v1/episodes/{ep['id']}/batches",
        headers=headers,
        json={
            "run_type": "gen_videos",
            "client_request_id": "click-dedup-001",
            "params": {"async_polls_required": 1},
            "execute_inline": True,
        },
    )
    assert r2.status_code == 202
    assert r2.json()["id"] == b1["id"]

    # Simulating Celery queue redelivery of an already-SUCCEEDED task must SKIP cleanly
    redeliver = execute_async_task_step(
        session_factory=db_session_factory,
        task_id=task_id,
        worker_id="duplicate-worker",
        storage=storage_backend,
    )
    assert redeliver.status == "SKIPPED"

    # External video API must have been submitted EXACTLY ONCE
    with db_session_factory() as db:
        t_row = db.get(AsyncTask, task_id)
        assert t_row is not None
        assert t_row.provider_request_id is not None
        assert MOCK_STATE.submit_counts[t_row.provider_request_id] == 1


def test_crash_after_external_job_id_reaper_resumes_polling_without_double_billing(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    storage_backend: LocalDiskStorageBackend,
) -> None:
    headers, user = register_and_get_headers(client, email="lease@example.com", username="leaser")
    _, ep, _ = _create_series_episode_shots(
        client,
        headers,
        shot_configs=[
            {
                "title": "第1镜 昂贵图生视频",
                "visual_prompt": "cyberpunk samurai duel in rain",
                "motion_mode": "i2v",
                "duration_sec": 1.2,
            }
        ],
    )

    with db_session_factory() as db:
        ep_row = db.get(Episode, uuid.UUID(ep["id"]))
        assert ep_row is not None
        batch, queued_ids = create_batch_run(
            db,
            user_id=uuid.UUID(user["id"]),
            episode=ep_row,
            run_type="gen_videos",
            params={"async_polls_required": 2},
        )
        task_id = queued_ids[0]

    # Step 1: Worker A submits job, persists external_job_id, and CRASHES while holding lease!
    crash_out = execute_async_task_step(
        session_factory=db_session_factory,
        task_id=task_id,
        worker_id="worker-A-crashed",
        storage=storage_backend,
        simulate_crash_after_submit=True,
    )
    assert crash_out.status == "CRASHED_SIMULATED"

    with db_session_factory() as db:
        t = db.get(AsyncTask, task_id)
        assert t is not None
        assert t.status == "POLLING"
        assert t.external_job_id is not None
        assert t.lease_owner == "worker-A-crashed"
        original_job_id = t.external_job_id
        req_id = t.provider_request_id
        assert req_id is not None
        assert MOCK_STATE.submit_counts[req_id] == 1

        # Before lease expires, another worker trying to execute MUST be rejected
        premature = execute_async_task_step(
            session_factory=db_session_factory,
            task_id=task_id,
            worker_id="worker-B-early",
            storage=storage_backend,
        )
        assert premature.status == "SKIPPED"

        # Expire lease to simulate crash timeout and run Reaper sweep
        t.lease_expires_at = utcnow() - timedelta(seconds=5)
        db.commit()

        recovered_ids = reap_expired_leases(db)
        assert recovered_ids == [task_id]

        db.refresh(t)
        assert t.status == "POLLING"
        assert t.recovery_count == 1
        assert t.lease_owner is None
        assert t.external_job_id == original_job_id

    # Step 2: Worker B takes over and polls original external_job_id to completion
    poll1 = execute_async_task_step(
        session_factory=db_session_factory,
        task_id=task_id,
        worker_id="worker-B-recovery",
        storage=storage_backend,
    )
    assert poll1.status == "POLLING"

    poll2 = execute_async_task_step(
        session_factory=db_session_factory,
        task_id=task_id,
        worker_id="worker-B-recovery",
        storage=storage_backend,
    )
    assert poll2.status == "SUCCEEDED"

    # CRITICAL INVARIANT: External submit count MUST STILL BE 1 (ZERO double billing!)
    assert MOCK_STATE.submit_counts[req_id] == 1

    with db_session_factory() as db:
        t_final = db.get(AsyncTask, task_id)
        assert t_final is not None
        assert t_final.status == "SUCCEEDED"
        assert t_final.result_candidate_id is not None
        cand = db.get(GenerationCandidate, t_final.result_candidate_id)
        assert cand is not None and cand.storage_key is not None
        assert storage_backend.exists(cand.storage_key)


def test_reaper_flags_uncertain_submit_window_to_prevent_blind_double_charge(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
) -> None:
    headers, user = register_and_get_headers(client, email="uncertain@example.com", username="unc")
    _, ep, _ = _create_series_episode_shots(
        client,
        headers,
        shot_configs=[{"title": "第1镜", "visual_prompt": "test", "motion_mode": "i2v"}],
    )
    with db_session_factory() as db:
        ep_row = db.get(Episode, uuid.UUID(ep["id"]))
        assert ep_row is not None
        _, queued_ids = create_batch_run(
            db,
            user_id=uuid.UUID(user["id"]),
            episode=ep_row,
            run_type="gen_videos",
        )
        t = db.get(AsyncTask, queued_ids[0])
        assert t is not None
        # Simulate crash right after external HTTP sent, before receiving external_job_id
        t.status = "SUBMITTING"
        t.provider_request_id = "req_in_flight_999"
        t.external_job_id = None
        t.lease_owner = "dead-worker"
        t.lease_expires_at = utcnow() - timedelta(seconds=10)
        db.commit()

        requeue = reap_expired_leases(db)
        assert requeue == []
        db.refresh(t)
        assert t.status == "FAILED"
        assert t.error_code == "UNKNOWN_SUBMIT_STATE"


def test_partial_success_transient_retry_no_model_switch_and_single_shot_retry(
    client: TestClient,
) -> None:
    headers, _ = register_and_get_headers(client, email="partial@example.com", username="partial")
    _, ep, shots = _create_series_episode_shots(
        client,
        headers,
        shot_configs=[
            {"title": "第1镜 瞬时限流后自愈", "visual_prompt": "sunrise mountain temple"},
            {
                "title": "第2镜 触发审核拦截",
                "visual_prompt": "forbidden scene [MODERATION_BLOCK]",
            },
            {"title": "第3镜 正常镜头", "visual_prompt": "quiet bamboo forest"},
        ],
    )

    resp = client.post(
        f"/api/v1/episodes/{ep['id']}/batches",
        headers=headers,
        json={
            "run_type": "gen_images",
            "shot_params_override": {
                shots[0]["id"]: {"fail_times": 2, "fail_error_code": "RATE_LIMITED"},
            },
            "execute_inline": True,
        },
    )
    assert resp.status_code == 202, resp.text
    batch = resp.json()
    assert batch["status"] == "PARTIAL_SUCCESS"
    assert batch["succeeded_items"] == 2
    assert batch["failed_items"] == 1

    tasks_by_shot = {t["shot_id"]: t for t in batch["tasks"]}
    # Shot 1 retried twice on RATE_LIMITED and succeeded on 3rd attempt with exact same provider
    assert tasks_by_shot[shots[0]["id"]]["status"] == "SUCCEEDED"
    assert tasks_by_shot[shots[0]["id"]]["attempt_count"] == 3
    assert tasks_by_shot[shots[0]["id"]]["provider"] == "mock"

    # Shot 2 failed immediately with CONTENT_MODERATION (no silent model switch!)
    t2 = tasks_by_shot[shots[1]["id"]]
    assert t2["status"] == "FAILED"
    assert t2["error_code"] == "CONTENT_MODERATION"
    assert t2["attempt_count"] == 1
    assert t2["provider"] == "mock"

    # Incremental single-shot SSE events must have been emitted for succeeded shots
    events = EVENT_BUS.get_recent_events(
        user_id=client.get("/api/v1/auth/me", headers=headers).json()["id"],
        episode_id=ep["id"],
    )
    ready_shots = {e["data"]["shot_id"] for e in events if e["event"] == "shot_candidate_ready"}
    assert ready_shots == {shots[0]["id"], shots[2]["id"]}

    # User fixes Shot 2 prompt and clicks one-click single-shot retry
    fix_resp = client.patch(
        f"/api/v1/shots/{shots[1]['id']}",
        headers=headers,
        json={"visual_prompt": "safe dramatic sword clash in mist"},
    )
    assert fix_resp.status_code == 200

    retry_resp = client.post(
        f"/api/v1/tasks/{t2['id']}/retry",
        headers=headers,
        json={"execute_inline": True},
    )
    assert retry_resp.status_code == 200, retry_resp.text
    assert retry_resp.json()["status"] == "SUCCEEDED"

    # Batch is now COMPLETED and Shot 1/3 were NOT re-run
    batch_after = client.get(f"/api/v1/batches/{batch['id']}", headers=headers).json()
    assert batch_after["status"] == "COMPLETED"
    assert batch_after["succeeded_items"] == 3
    assert batch_after["failed_items"] == 0
    tasks_after = {t["shot_id"]: t for t in batch_after["tasks"]}
    assert tasks_after[shots[2]["id"]]["attempt_count"] == 1


def test_cooperative_batch_cancellation_preserves_completed_shots(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
    storage_backend: LocalDiskStorageBackend,
) -> None:
    headers, user = register_and_get_headers(client, email="cancel@example.com", username="canc")
    _, ep, shots = _create_series_episode_shots(
        client,
        headers,
        shot_configs=[
            {"title": f"第{i}镜", "visual_prompt": f"scene {i}"}
            for i in range(1, 5)
        ],
    )
    with db_session_factory() as db:
        ep_row = db.get(Episode, uuid.UUID(ep["id"]))
        assert ep_row is not None
        batch, queued_ids = create_batch_run(
            db,
            user_id=uuid.UUID(user["id"]),
            episode=ep_row,
            run_type="gen_images",
        )
        batch_id = batch.id

    # Execute only first 2 shots
    for tid in queued_ids[:2]:
        out = execute_async_task_step(
            session_factory=db_session_factory,
            task_id=tid,
            worker_id="w1",
            storage=storage_backend,
        )
        assert out.status == "SUCCEEDED"

    # Cancel batch mid-flight via REST API
    cancel_resp = client.post(f"/api/v1/batches/{batch_id}/cancel", headers=headers)
    assert cancel_resp.status_code == 200, cancel_resp.text
    cancelled_batch = cancel_resp.json()
    assert cancelled_batch["cancel_requested"] is True
    assert cancelled_batch["status"] == "CANCELLED"
    assert cancelled_batch["succeeded_items"] == 2
    assert cancelled_batch["cancelled_items"] == 2

    # First 2 shots still have their generated image candidates selected!
    for idx in (0, 1):
        s_data = client.get(f"/api/v1/shots/{shots[idx]['id']}", headers=headers).json()
        assert s_data["selected_image_candidate_id"] is not None


def test_full_auto_pipeline_mixed_motion_ai_bgm_ffmpeg_mp4_and_sse(
    client: TestClient,
) -> None:
    headers_a, _ = register_and_get_headers(client, email="auto@example.com", username="auto")
    headers_b, _ = register_and_get_headers(client, email="other@example.com", username="other")
    _, ep, _ = _create_series_episode_shots(
        client,
        headers_a,
        script_content="月圆之夜，白衣剑客立于山巅。\n长剑出鞘，漫天樱花随风斩裂。",
    )

    # 1. Generate AI BGM first so final MP4 mixes real background music
    bgm_batch = client.post(
        f"/api/v1/episodes/{ep['id']}/batches",
        headers=headers_a,
        json={
            "run_type": "gen_bgm",
            "params": {"prompt": "epic guofeng sword battle", "duration_sec": 3.0},
            "execute_inline": True,
        },
    )
    assert bgm_batch.status_code == 202, bgm_batch.text
    assert bgm_batch.json()["status"] == "COMPLETED"

    # 2. Run full_auto_pipeline: split_shots -> gen_images -> gen_videos + gen_audio -> render_mp4
    auto_resp = client.post(
        f"/api/v1/episodes/{ep['id']}/batches",
        headers=headers_a,
        json={
            "run_type": "full_auto_pipeline",
            "params": {"async_polls_required": 1},
            "execute_inline": True,
        },
    )
    assert auto_resp.status_code == 202, auto_resp.text
    auto_batch = auto_resp.json()
    assert auto_batch["workflow_mode"] == "full_auto"
    assert auto_batch["status"] == "COMPLETED"
    assert auto_batch["failed_items"] == 0

    # Verify shots were created and all selected candidates populated
    shots = client.get(f"/api/v1/episodes/{ep['id']}/shots", headers=headers_a).json()
    assert len(shots) == 2
    for s in shots:
        assert s["selected_image_candidate_id"] is not None
        assert s["selected_video_candidate_id"] is not None
        assert s["selected_tts_candidate_id"] is not None

    # Verify real FFmpeg MP4 render export + Range preview + attachment download + IDOR guard
    renders = client.get(f"/api/v1/episodes/{ep['id']}/renders", headers=headers_a).json()
    assert len(renders) == 1
    render = renders[0]
    assert render["status"] == "succeeded"
    assert render["file_size_bytes"] > 1000
    assert render["duration_sec"] >= 4.0
    assert "月圆之夜" in render["manifest_json"]["subtitles_srt"]

    preview = client.get(
        f"/api/v1/renders/{render['id']}/file",
        headers={**headers_a, "Range": "bytes=0-63"},
    )
    assert preview.status_code == 206
    assert b"ftyp" in preview.content  # Genuine MP4 container header!

    download = client.get(
        f"/api/v1/renders/{render['id']}/file",
        headers=headers_a,
        params={"download": "true"},
    )
    assert download.status_code == 200
    assert "attachment" in download.headers["Content-Disposition"]

    # Cross-user isolation on renders and batches
    assert client.get(f"/api/v1/renders/{render['id']}/file", headers=headers_b).status_code == 404
    assert client.get(f"/api/v1/batches/{auto_batch['id']}", headers=headers_b).status_code == 404

    # Verify SSE endpoint replays recent events cleanly
    sse_resp = client.get(
        f"/api/v1/episodes/{ep['id']}/events",
        headers=headers_a,
        params={"include_recent": "true", "max_events": 3},
    )
    assert sse_resp.status_code == 200
    assert "text/event-stream" in sse_resp.headers["content-type"]
    assert "event: " in sse_resp.text
    assert "data: " in sse_resp.text

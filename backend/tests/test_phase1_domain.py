from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from app.services.storage import LocalDiskStorageBackend, StorageError
from tests.conftest import register_and_get_headers


def test_budget_policy_and_validation(client: TestClient) -> None:
    headers, _ = register_and_get_headers(client, email="budget@example.com", username="budgeter")

    default_policy = client.get("/api/v1/budget-policy", headers=headers)
    assert default_policy.status_code == 200
    assert float(default_policy.json()["default_batch_limit_usd"]) == 5.0

    bad = client.put(
        "/api/v1/budget-policy",
        headers=headers,
        json={
            "default_batch_limit_usd": "3.000000",
            "daily_limit_usd": "50.000000",
            "monthly_limit_usd": "20.000000",
            "currency": "USD",
        },
    )
    assert bad.status_code == 422

    good = client.put(
        "/api/v1/budget-policy",
        headers=headers,
        json={
            "default_batch_limit_usd": "8.500000",
            "daily_limit_usd": "30.000000",
            "monthly_limit_usd": "300.000000",
            "currency": "USD",
        },
    )
    assert good.status_code == 200
    assert float(good.json()["daily_limit_usd"]) == 30.0


def test_storage_path_traversal_protection(tmp_path: Path) -> None:
    storage = LocalDiskStorageBackend(tmp_path / "vault")
    with pytest.raises(StorageError):
        storage.resolve_local_path("../../etc/passwd")
    with pytest.raises(StorageError):
        storage.delete("../outside.txt")


def test_cross_project_assets_range_preview_and_reference_guard(
    client: TestClient,
) -> None:
    headers_a, _ = register_and_get_headers(client, email="a1@example.com", username="authorA")
    headers_b, _ = register_and_get_headers(client, email="b1@example.com", username="authorB")

    # Upload user BGM audio asset
    bgm_bytes = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    upload_resp = client.post(
        "/api/v1/assets/upload",
        headers=headers_a,
        data={
            "asset_type": "bgm",
            "name": "热血战斗BGM",
            "description": "高潮打斗配乐",
            "prompt_tags": "epic, orchestral",
        },
        files={"file": ("battle.mp3", bgm_bytes, "audio/mpeg")},
    )
    assert upload_resp.status_code == 201, upload_resp.text
    bgm = upload_resp.json()
    assert bgm["source"] == "user_uploaded"
    assert bgm["file_size_bytes"] == len(bgm_bytes)
    assert len(bgm["sha256"]) == 64

    # Online Range preview (HTTP 206) and attachment download
    partial = client.get(
        f"/api/v1/assets/{bgm['id']}/file",
        headers={**headers_a, "Range": "bytes=10-19"},
    )
    assert partial.status_code == 206
    assert partial.content == b"ABCDEFGHIJ"
    assert partial.headers["Content-Range"] == f"bytes 10-19/{len(bgm_bytes)}"

    download = client.get(
        f"/api/v1/assets/{bgm['id']}/file",
        headers=headers_a,
        params={"download": "true"},
    )
    assert download.status_code == 200
    assert download.content == bgm_bytes
    assert "attachment" in download.headers["Content-Disposition"]

    # User B cannot access User A's asset file
    assert client.get(f"/api/v1/assets/{bgm['id']}/file", headers=headers_b).status_code == 404

    # Link asset to a Series -> deletion without force must return 409 confirmation guard
    series = client.post(
        "/api/v1/series",
        headers=headers_a,
        json={"title": "赛博仙侠录", "genre": "国漫热血"},
    ).json()
    ref_resp = client.post(
        f"/api/v1/assets/{bgm['id']}/references",
        headers=headers_a,
        json={"series_id": series["id"], "usage_role": "bgm"},
    )
    assert ref_resp.status_code == 201

    listed = client.get("/api/v1/assets", headers=headers_a).json()
    assert listed[0]["reference_count"] == 1

    blocked_del = client.delete(f"/api/v1/assets/{bgm['id']}", headers=headers_a)
    assert blocked_del.status_code == 409
    assert blocked_del.json()["detail"]["code"] == "ASSET_IN_USE_REQUIRES_CONFIRMATION"
    assert blocked_del.json()["detail"]["reference_count"] == 1

    forced_del = client.delete(
        f"/api/v1/assets/{bgm['id']}",
        headers=headers_a,
        params={"force": "true"},
    )
    assert forced_del.status_code == 204
    assert client.get(f"/api/v1/assets/{bgm['id']}", headers=headers_a).status_code == 404


def test_multi_episode_continuity_revisions_shots_candidates_and_ledger(
    client: TestClient,
    storage_backend: LocalDiskStorageBackend,
) -> None:
    headers, _ = register_and_get_headers(client, email="manga@example.com", username="mangaka")

    # Reusable character asset
    hero = client.post(
        "/api/v1/assets",
        headers=headers,
        json={
            "asset_type": "character",
            "name": "林渊",
            "description": "黑衣少年剑客，左眉有疤",
            "prompt_tags": "anime boy, black hanfu, scar on left eyebrow",
            "voice_id": "voice_young_hero_01",
        },
    ).json()

    series = client.post(
        "/api/v1/series",
        headers=headers,
        json={
            "title": "剑鸣九霄",
            "synopsis": "少年逆天改命的热血漫剧",
            "visual_style_preset": "cel-shaded dark anime",
            "default_workflow_mode": "staged",
        },
    ).json()
    client.post(
        f"/api/v1/assets/{hero['id']}/references",
        headers=headers,
        json={"series_id": series["id"], "usage_role": "character"},
    )

    # Episode 1 with structured recap & character state snapshot
    ep1 = client.post(
        f"/api/v1/series/{series['id']}/episodes",
        headers=headers,
        json={
            "title": "第1集 断剑觉醒",
            "script_content": "暴雨夜，林渊在古庙拾起断剑。",
            "recap_summary": {
                "summary_text": "林渊觉醒古剑剑灵，击退黑衣杀手。",
                "key_events": ["古庙遇袭", "断剑认主"],
                "unresolved_hooks": ["幕后黑手身份未知"],
            },
            "character_state_snapshot": [
                {"name": "林渊", "location": "青云镇客栈", "status": "左臂轻伤", "item": "青冥断剑"}
            ],
        },
    ).json()
    assert ep1["episode_number"] == 1
    assert ep1["version"] == 1

    # Optimistic locking & rollback on Episode 1
    ep1_v2 = client.patch(
        f"/api/v1/episodes/{ep1['id']}",
        headers=headers,
        json={
            "script_content": "修订版剧本：雷雨交加的古庙中，林渊拔出断剑。",
            "expected_version": 1,
            "change_summary": "强化开头氛围",
        },
    )
    assert ep1_v2.status_code == 200
    assert ep1_v2.json()["version"] == 2

    stale_update = client.patch(
        f"/api/v1/episodes/{ep1['id']}",
        headers=headers,
        json={"script_content": "冲突写入", "expected_version": 1},
    )
    assert stale_update.status_code == 409
    assert stale_update.json()["detail"]["code"] == "OPTIMISTIC_LOCK_CONFLICT"

    ep_revs = client.get(f"/api/v1/episodes/{ep1['id']}/revisions", headers=headers).json()
    assert len(ep_revs) == 2
    v1_rev = next(r for r in ep_revs if r["version_number"] == 1)
    rolled_back = client.post(
        f"/api/v1/episodes/{ep1['id']}/rollback/{v1_rev['id']}",
        headers=headers,
    ).json()
    assert rolled_back["version"] == 3
    assert rolled_back["script_content"] == "暴雨夜，林渊在古庙拾起断剑。"

    # Episode 2 auto-increments episode_number and loads structured continuity context
    ep2 = client.post(
        f"/api/v1/series/{series['id']}/episodes",
        headers=headers,
        json={"title": "第2集 暗流涌动", "workflow_mode": "full_auto"},
    ).json()
    assert ep2["episode_number"] == 2
    assert ep2["workflow_mode"] == "full_auto"

    ctx = client.get(f"/api/v1/episodes/{ep2['id']}/continuity-context", headers=headers).json()
    assert ctx["current_episode_number"] == 2
    assert len(ctx["previous_episode_recaps"]) == 1
    recap_events = ctx["previous_episode_recaps"][0]["recap_summary"]["key_events"]
    assert recap_events == ["古庙遇袭", "断剑认主"]
    assert ctx["latest_character_states"][0]["item"] == "青冥断剑"
    assert ctx["bound_assets"][0]["name"] == "林渊"

    # Shots with optional motion_mode + edit revision + rollback
    shot = client.post(
        f"/api/v1/episodes/{ep1['id']}/shots",
        headers=headers,
        json={
            "title": "第1镜 雨夜拔剑",
            "narration_or_dialogue": "这把剑，今日必饮血！",
            "speaker_asset_id": hero["id"],
            "emotion": "fierce",
            "visual_prompt": "anime boy drawing glowing broken sword in heavy rain",
            "motion_mode": "i2v",
            "duration_sec": 4.5,
        },
    ).json()
    assert shot["motion_mode"] == "i2v"
    assert shot["is_user_edited"] is False

    edited_shot = client.patch(
        f"/api/v1/shots/{shot['id']}",
        headers=headers,
        json={
            "motion_mode": "ken_burns_2_5d",
            "expected_version": 1,
            "change_summary": "改用低成本2.5D运镜",
        },
    ).json()
    assert edited_shot["is_user_edited"] is True
    assert edited_shot["version"] == 2
    assert edited_shot["motion_mode"] == "ken_burns_2_5d"

    # Multiple draw-card candidates + select + upload + hard delete cleanup
    cand1 = client.post(
        f"/api/v1/shots/{shot['id']}/candidates",
        headers={**headers, "X-Trace-Id": "tr_shot_gen_001"},
        json={
            "media_type": "image",
            "provider": "mock",
            "model_name": "mock-flux-1",
            "prompt_snapshot": "prompt v1",
            "params_json": {"seed": 42, "steps": 28, "width": 1280, "height": 720},
            "latency_ms": 1450,
            "estimated_cost_usd": "0.040000",
            "auto_select": True,
        },
    ).json()

    cand2 = client.post(
        f"/api/v1/shots/{shot['id']}/candidates/upload",
        headers=headers,
        data={
            "media_type": "image",
            "provider": "mock",
            "model_name": "mock-flux-1",
            "prompt_snapshot": "prompt v2",
            "params_json": '{"seed": 99}',
            "auto_select": "true",
        },
        files={"file": ("shot1_v2.png", b"\x89PNG\r\n\x1a\nFAKEPNGDATA", "image/png")},
    ).json()
    assert cand2["params_json"]["seed"] == 99

    # Verify shot now points to cand2, then switch back to cand1, then hard delete cand2
    shot_after = client.get(f"/api/v1/shots/{shot['id']}", headers=headers).json()
    assert shot_after["selected_image_candidate_id"] == cand2["id"]

    assert storage_backend.exists(cand2["storage_key"]) is True
    del_resp = client.delete(
        f"/api/v1/candidates/{cand2['id']}",
        headers=headers,
        params={"hard_delete": "true"},
    )
    assert del_resp.status_code == 204
    assert storage_backend.exists(cand2["storage_key"]) is False

    shot_cleared = client.get(f"/api/v1/shots/{shot['id']}", headers=headers).json()
    assert shot_cleared["selected_image_candidate_id"] is None

    reselected = client.post(
        f"/api/v1/shots/{shot['id']}/candidates/{cand1['id']}/select",
        headers=headers,
    ).json()
    assert reselected["selected_image_candidate_id"] == cand1["id"]

    # Usage ledger query by trace_id & shot_id
    ledger = client.get(
        "/api/v1/ledger",
        headers=headers,
        params={"trace_id": "tr_shot_gen_001", "shot_id": shot["id"]},
    ).json()
    assert ledger["total_calls"] == 1
    assert float(ledger["total_estimated_cost_usd"]) == pytest.approx(0.04)
    assert ledger["avg_latency_ms"] == 1450.0


def test_alembic_upgrade_and_downgrade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    sqlite_url = f"sqlite:///{(tmp_path / 'alembic_test.db').as_posix()}"

    from app.core import config as config_mod

    monkeypatch.setenv("DATABASE_URL", sqlite_url)
    config_mod.get_settings.cache_clear()
    try:
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
        command.upgrade(cfg, "head")
        command.downgrade(cfg, "base")
        command.upgrade(cfg, "head")
    finally:
        config_mod.get_settings.cache_clear()

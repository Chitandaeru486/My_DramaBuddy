from __future__ import annotations

import logging
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.trace import get_trace_id, set_trace_id
from app.db.base import utcnow
from app.db.models import (
    Asset,
    AsyncTask,
    BatchRun,
    BudgetPolicy,
    Episode,
    GenerationCandidate,
    RenderExport,
    Series,
    Shot,
    UsageLedger,
)
from app.providers.errors import ProviderError
from app.providers.registry import build_provider_adapter, resolve_user_credential
from app.services.budget_guard import (
    check_two_tier_budget,
    estimate_task_unit_cost,
    pause_batch_for_budget_exceeded,
)
from app.services.episode_memory import build_episode_continuity_context
from app.services.event_bus import EVENT_BUS
from app.services.ffmpeg_renderer import (
    FFmpegRenderError,
    ShotRenderSpec,
    compose_episode_mp4,
    render_2_5d_clip,
    render_static_clip,
)
from app.services.storage import StorageBackend, get_storage_backend

logger = logging.getLogger(__name__)

DEFAULT_LEASE_TTL_SEC = 60
TERMINAL_TASK_STATUSES = frozenset({"SUCCEEDED", "FAILED", "CANCELLED"})
ACTIVE_TASK_STATUSES = frozenset(
    {"WAITING_DEPS", "QUEUED", "CLAIMED", "SUBMITTING", "POLLING", "RETRY_WAIT"}
)


@dataclass(frozen=True, slots=True)
class TaskExecutionOutcome:
    task_id: uuid.UUID
    status: str
    requeue_delay_sec: int | None = None
    next_task_ids: tuple[uuid.UUID, ...] = ()
    skipped_reason: str | None = None


class LeaseHeartbeater:
    """Background daemon thread renewing a claimed task's lease with fencing-epoch validation."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        task_id: uuid.UUID,
        worker_id: str,
        lease_epoch: int,
        lease_ttl_sec: int = DEFAULT_LEASE_TTL_SEC,
    ) -> None:
        self._session_factory = session_factory
        self._task_id = task_id
        self._worker_id = worker_id
        self._lease_epoch = lease_epoch
        self._lease_ttl_sec = lease_ttl_sec
        self._interval = max(1.0, lease_ttl_sec / 4.0)
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._thread.join(timeout=2.0)

    def _run(self) -> None:
        while not self._stop_event.wait(self._interval):
            try:
                now = utcnow()
                with self._session_factory() as db:
                    res = db.execute(
                        update(AsyncTask)
                        .where(
                            AsyncTask.id == self._task_id,
                            AsyncTask.lease_owner == self._worker_id,
                            AsyncTask.lease_epoch == self._lease_epoch,
                            AsyncTask.status.in_(("CLAIMED", "SUBMITTING", "POLLING")),
                        )
                        .values(
                            lease_expires_at=now + timedelta(seconds=self._lease_ttl_sec),
                            last_heartbeat_at=now,
                        )
                    )
                    db.commit()
                    if res.rowcount == 0:
                        break
            except Exception:
                logger.exception("Lease heartbeat error for task_id=%s", self._task_id)
                break


def _resolve_capability_for_task(task_type: str) -> str | None:
    return {
        "split_shots": "text",
        "gen_image": "image",
        "gen_video_i2v": "video",
        "gen_tts": "tts",
        "gen_bgm": "music",
    }.get(task_type)


def _get_default_batch_limit(db: Session, user_id: uuid.UUID) -> Decimal:
    policy = db.scalar(select(BudgetPolicy).where(BudgetPolicy.user_id == user_id))
    return policy.default_batch_limit_usd if policy is not None else Decimal("5.000000")


def _select_target_shots(
    db: Session,
    *,
    user_id: uuid.UUID,
    episode_id: uuid.UUID,
    shot_ids: list[uuid.UUID] | None,
) -> list[Shot]:
    stmt = select(Shot).where(
        Shot.episode_id == episode_id,
        Shot.user_id == user_id,
        Shot.deleted_at.is_(None),
    )
    if shot_ids:
        stmt = stmt.where(Shot.id.in_(shot_ids))
    return list(db.scalars(stmt.order_by(Shot.order_index.asc(), Shot.created_at.asc())).all())


def _create_shot_tasks_for_stage(
    db: Session,
    *,
    batch: BatchRun,
    shots: list[Shot],
    stage_name: str,
    stage_order: int,
    initial_status: str,
    credential_map: dict[str, str],
    params: dict[str, Any],
    shot_params_override: dict[str, dict[str, Any]],
) -> list[AsyncTask]:
    created: list[AsyncTask] = []
    for shot in shots:
        if stage_name == "gen_images":
            task_type = "gen_image"
        elif stage_name == "gen_videos":
            if shot.motion_mode == "i2v":
                task_type = "gen_video_i2v"
            elif shot.motion_mode == "ken_burns_2_5d":
                task_type = "gen_video_2_5d"
            else:
                task_type = "gen_video_static"
        elif stage_name == "gen_audio":
            task_type = "gen_tts"
        else:
            raise ValueError(f"Unsupported shot stage: {stage_name}")

        cap = _resolve_capability_for_task(task_type)
        cred_id_str = credential_map.get(cap or "") if cap else None
        cred_uuid = uuid.UUID(cred_id_str) if cred_id_str else None
        cred = (
            resolve_user_credential(
                db, user_id=batch.user_id, capability=cap, credential_id=cred_uuid
            )
            if cap
            else None
        )
        provider = cred.provider if cred else ("ffmpeg" if cap is None else "mock")
        default_model = "ffmpeg-local" if cap is None else "mock-default"
        model_name = cred.model_name if cred else default_model

        merged_params = {**params, **shot_params_override.get(str(shot.id), {})}
        idem_key = f"batch:{batch.id}:stage:{stage_order}:shot:{shot.id}:{task_type}"
        task = AsyncTask(
            batch_run_id=batch.id,
            trace_id=batch.trace_id,
            user_id=batch.user_id,
            episode_id=batch.episode_id,
            shot_id=shot.id,
            stage_name=stage_name,
            stage_order=stage_order,
            task_type=task_type,
            idempotency_key=idem_key,
            status=initial_status,
            credential_id=cred.id if cred else None,
            provider=provider,
            model_name=model_name,
            input_payload={"params": merged_params},
        )
        db.add(task)
        created.append(task)
    return created


def create_batch_run(
    db: Session,
    *,
    user_id: uuid.UUID,
    episode: Episode,
    run_type: str,
    shot_ids: list[uuid.UUID] | None = None,
    credential_map: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    shot_params_override: dict[str, dict[str, Any]] | None = None,
    budget_limit_usd: Decimal | None = None,
    client_request_id: str | None = None,
) -> tuple[BatchRun, list[uuid.UUID]]:
    """Create a BatchRun and all initial AsyncTasks with strict idempotency keys."""
    trace_id = get_trace_id()
    cred_map = credential_map or {}
    base_params = params or {}
    per_shot_params = shot_params_override or {}

    if client_request_id:
        existing = db.scalar(
            select(BatchRun).where(
                BatchRun.user_id == user_id,
                BatchRun.episode_id == episode.id,
                BatchRun.run_type == run_type,
                BatchRun.config_json["client_request_id"].as_string() == client_request_id,
            )
        )
        if existing is not None:
            queued_ids = [
                t.id
                for t in db.scalars(
                    select(AsyncTask).where(
                        AsyncTask.batch_run_id == existing.id,
                        AsyncTask.status == "QUEUED",
                    )
                ).all()
            ]
            return existing, queued_ids

    workflow_mode = "full_auto" if run_type == "full_auto_pipeline" else "staged"
    limit_usd = (
        budget_limit_usd
        if budget_limit_usd is not None
        else _get_default_batch_limit(db, user_id)
    )

    batch = BatchRun(
        trace_id=trace_id,
        user_id=user_id,
        series_id=episode.series_id,
        episode_id=episode.id,
        run_type=run_type,
        workflow_mode=workflow_mode,
        status="QUEUED",
        budget_limit_usd=limit_usd,
        config_json={
            "credential_map": cred_map,
            "params": base_params,
            "shot_params_override": per_shot_params,
            "client_request_id": client_request_id,
        },
    )
    db.add(batch)
    db.flush()

    created_tasks: list[AsyncTask] = []

    if run_type == "split_shots":
        batch.current_stage = "split_shots"
        cred_str = cred_map.get("text")
        cred = resolve_user_credential(
            db,
            user_id=user_id,
            capability="text",
            credential_id=uuid.UUID(cred_str) if cred_str else None,
        )
        task = AsyncTask(
            batch_run_id=batch.id,
            trace_id=trace_id,
            user_id=user_id,
            episode_id=episode.id,
            stage_name="split_shots",
            stage_order=1,
            task_type="split_shots",
            idempotency_key=f"batch:{batch.id}:stage:1:split_shots",
            status="QUEUED",
            credential_id=cred.id if cred else None,
            provider=cred.provider if cred else "mock",
            model_name=cred.model_name if cred else "mock-text",
            input_payload={"params": base_params},
        )
        db.add(task)
        created_tasks.append(task)

    elif run_type in ("gen_images", "gen_videos", "gen_audio"):
        shots = _select_target_shots(
            db, user_id=user_id, episode_id=episode.id, shot_ids=shot_ids
        )
        if not shots:
            raise ValueError("当前单集没有可执行的目标分镜，请先创建或拆解分镜。")
        batch.current_stage = run_type
        created_tasks.extend(
            _create_shot_tasks_for_stage(
                db,
                batch=batch,
                shots=shots,
                stage_name=run_type,
                stage_order=1,
                initial_status="QUEUED",
                credential_map=cred_map,
                params=base_params,
                shot_params_override=per_shot_params,
            )
        )

    elif run_type == "gen_bgm":
        batch.current_stage = "gen_bgm"
        cred_str = cred_map.get("music")
        cred = resolve_user_credential(
            db,
            user_id=user_id,
            capability="music",
            credential_id=uuid.UUID(cred_str) if cred_str else None,
        )
        task = AsyncTask(
            batch_run_id=batch.id,
            trace_id=trace_id,
            user_id=user_id,
            episode_id=episode.id,
            stage_name="gen_bgm",
            stage_order=1,
            task_type="gen_bgm",
            idempotency_key=f"batch:{batch.id}:stage:1:gen_bgm",
            status="QUEUED",
            credential_id=cred.id if cred else None,
            provider=cred.provider if cred else "mock",
            model_name=cred.model_name if cred else "mock-music",
            input_payload={"params": base_params},
        )
        db.add(task)
        created_tasks.append(task)

    elif run_type == "render_mp4":
        batch.current_stage = "render_mp4"
        task = AsyncTask(
            batch_run_id=batch.id,
            trace_id=trace_id,
            user_id=user_id,
            episode_id=episode.id,
            stage_name="render_mp4",
            stage_order=1,
            task_type="render_mp4",
            idempotency_key=f"batch:{batch.id}:stage:1:render_mp4",
            status="QUEUED",
            provider="ffmpeg",
            model_name="ffmpeg-local",
            input_payload={"params": base_params},
        )
        db.add(task)
        created_tasks.append(task)

    elif run_type == "full_auto_pipeline":
        shots = _select_target_shots(
            db, user_id=user_id, episode_id=episode.id, shot_ids=shot_ids
        )
        if not shots:
            # Stage 1: split_shots first; next stages spawn when Stage 1 finishes
            batch.current_stage = "split_shots"
            cred_str = cred_map.get("text")
            cred = resolve_user_credential(
                db,
                user_id=user_id,
                capability="text",
                credential_id=uuid.UUID(cred_str) if cred_str else None,
            )
            split_task = AsyncTask(
                batch_run_id=batch.id,
                trace_id=trace_id,
                user_id=user_id,
                episode_id=episode.id,
                stage_name="split_shots",
                stage_order=1,
                task_type="split_shots",
                idempotency_key=f"batch:{batch.id}:stage:1:split_shots",
                status="QUEUED",
                credential_id=cred.id if cred else None,
                provider=cred.provider if cred else "mock",
                model_name=cred.model_name if cred else "mock-text",
                input_payload={"params": base_params, "spawn_full_auto_after_split": True},
            )
            db.add(split_task)
            created_tasks.append(split_task)
        else:
            batch.current_stage = "gen_images"
            created_tasks.extend(
                _create_shot_tasks_for_stage(
                    db,
                    batch=batch,
                    shots=shots,
                    stage_name="gen_images",
                    stage_order=1,
                    initial_status="QUEUED",
                    credential_map=cred_map,
                    params=base_params,
                    shot_params_override=per_shot_params,
                )
            )
            created_tasks.extend(
                _create_shot_tasks_for_stage(
                    db,
                    batch=batch,
                    shots=shots,
                    stage_name="gen_videos",
                    stage_order=2,
                    initial_status="WAITING_DEPS",
                    credential_map=cred_map,
                    params=base_params,
                    shot_params_override=per_shot_params,
                )
            )
            created_tasks.extend(
                _create_shot_tasks_for_stage(
                    db,
                    batch=batch,
                    shots=shots,
                    stage_name="gen_audio",
                    stage_order=2,
                    initial_status="WAITING_DEPS",
                    credential_map=cred_map,
                    params=base_params,
                    shot_params_override=per_shot_params,
                )
            )
            render_task = AsyncTask(
                batch_run_id=batch.id,
                trace_id=trace_id,
                user_id=user_id,
                episode_id=episode.id,
                stage_name="render_mp4",
                stage_order=3,
                task_type="render_mp4",
                idempotency_key=f"batch:{batch.id}:stage:3:render_mp4",
                status="WAITING_DEPS",
                provider="ffmpeg",
                model_name="ffmpeg-local",
                input_payload={"params": base_params},
            )
            db.add(render_task)
            created_tasks.append(render_task)
    else:
        raise ValueError(f"Unsupported run_type: {run_type}")

    batch.total_items = len(created_tasks)
    db.commit()
    db.refresh(batch)

    queued_ids = [t.id for t in created_tasks if t.status == "QUEUED"]
    EVENT_BUS.publish(
        user_id=str(user_id),
        episode_id=str(episode.id),
        event_type="batch_status_changed",
        payload={
            "batch_run_id": str(batch.id),
            "run_type": batch.run_type,
            "status": batch.status,
            "total_items": batch.total_items,
        },
    )
    return batch, queued_ids


def claim_task(
    db: Session,
    *,
    task_id: uuid.UUID,
    worker_id: str,
    lease_ttl_sec: int = DEFAULT_LEASE_TTL_SEC,
) -> tuple[AsyncTask | None, int]:
    """Atomically claim a QUEUED/POLLING/RETRY_WAIT task with a monotonic lease epoch."""
    now = utcnow()
    lease_until = now + timedelta(seconds=lease_ttl_sec)
    res = db.execute(
        update(AsyncTask)
        .where(
            AsyncTask.id == task_id,
            AsyncTask.status.in_(("QUEUED", "POLLING", "RETRY_WAIT")),
            or_(AsyncTask.lease_expires_at.is_(None), AsyncTask.lease_expires_at < now),
        )
        .values(
            lease_owner=worker_id,
            lease_epoch=AsyncTask.lease_epoch + 1,
            lease_expires_at=lease_until,
            last_heartbeat_at=now,
            started_at=AsyncTask.started_at,
        )
    )
    db.commit()
    if res.rowcount != 1:
        return None, 0

    task = db.get(AsyncTask, task_id)
    if task is None:
        return None, 0

    if task.started_at is None:
        task.started_at = now
    if task.status in ("QUEUED", "RETRY_WAIT"):
        task.status = "CLAIMED"
        task.attempt_count += 1
    db.commit()
    db.refresh(task)
    return task, task.lease_epoch


def _is_fencing_valid(db: Session, task_id: uuid.UUID, worker_id: str, epoch: int) -> bool:
    task = db.get(AsyncTask, task_id)
    return (
        task is not None
        and task.lease_owner == worker_id
        and task.lease_epoch == epoch
    )


def _sync_batch_counters_and_advance(
    db: Session,
    batch_id: uuid.UUID,
) -> tuple[BatchRun, list[uuid.UUID]]:
    """Recompute batch summary counters and promote next pipeline stage if ready."""
    batch = db.get(BatchRun, batch_id)
    if batch is None:
        raise ValueError(f"Batch not found: {batch_id}")

    tasks = list(
        db.scalars(
            select(AsyncTask)
            .where(AsyncTask.batch_run_id == batch.id)
            .order_by(AsyncTask.stage_order.asc(), AsyncTask.created_at.asc())
        ).all()
    )

    # Dynamic expansion if full_auto_pipeline started with split_shots and split just succeeded
    if batch.run_type == "full_auto_pipeline" and not batch.cancel_requested:
        split_tasks = [t for t in tasks if t.task_type == "split_shots"]
        if (
            len(split_tasks) == 1
            and split_tasks[0].status == "SUCCEEDED"
            and split_tasks[0].input_payload.get("spawn_full_auto_after_split")
            and len(tasks) == 1
        ):
            shots = _select_target_shots(
                db, user_id=batch.user_id, episode_id=batch.episode_id, shot_ids=None
            )
            cfg = batch.config_json or {}
            if shots:
                new_tasks: list[AsyncTask] = []
                new_tasks.extend(
                    _create_shot_tasks_for_stage(
                        db,
                        batch=batch,
                        shots=shots,
                        stage_name="gen_images",
                        stage_order=2,
                        initial_status="WAITING_DEPS",
                        credential_map=cfg.get("credential_map") or {},
                        params=cfg.get("params") or {},
                        shot_params_override=cfg.get("shot_params_override") or {},
                    )
                )
                new_tasks.extend(
                    _create_shot_tasks_for_stage(
                        db,
                        batch=batch,
                        shots=shots,
                        stage_name="gen_videos",
                        stage_order=3,
                        initial_status="WAITING_DEPS",
                        credential_map=cfg.get("credential_map") or {},
                        params=cfg.get("params") or {},
                        shot_params_override=cfg.get("shot_params_override") or {},
                    )
                )
                new_tasks.extend(
                    _create_shot_tasks_for_stage(
                        db,
                        batch=batch,
                        shots=shots,
                        stage_name="gen_audio",
                        stage_order=3,
                        initial_status="WAITING_DEPS",
                        credential_map=cfg.get("credential_map") or {},
                        params=cfg.get("params") or {},
                        shot_params_override=cfg.get("shot_params_override") or {},
                    )
                )
                render_t = AsyncTask(
                    batch_run_id=batch.id,
                    trace_id=batch.trace_id,
                    user_id=batch.user_id,
                    episode_id=batch.episode_id,
                    stage_name="render_mp4",
                    stage_order=4,
                    task_type="render_mp4",
                    idempotency_key=f"batch:{batch.id}:stage:4:render_mp4",
                    status="WAITING_DEPS",
                    provider="ffmpeg",
                    model_name="ffmpeg-local",
                    input_payload={"params": cfg.get("params") or {}},
                )
                db.add(render_t)
                new_tasks.append(render_t)
                db.flush()
                tasks.extend(new_tasks)

    promoted_ids: list[uuid.UUID] = []
    if not batch.cancel_requested:
        # Check whether any non-WAITING active tasks remain
        in_flight = [
            t
            for t in tasks
            if t.status in ("QUEUED", "CLAIMED", "SUBMITTING", "POLLING", "RETRY_WAIT")
        ]
        waiting = [t for t in tasks if t.status == "WAITING_DEPS"]
        if not in_flight and waiting:
            # Promote the earliest waiting stage_order if prior stages had at least 1 success
            succeeded_any = any(t.status == "SUCCEEDED" for t in tasks)
            if succeeded_any:
                next_order = min(t.stage_order for t in waiting)
                for wt in waiting:
                    if wt.stage_order == next_order:
                        wt.status = "QUEUED"
                        promoted_ids.append(wt.id)
                        batch.current_stage = wt.stage_name
            else:
                for wt in waiting:
                    wt.status = "CANCELLED"
                    wt.error_message = "前置阶段全部失败，已中止后续流水线阶段。"
                    wt.finished_at = utcnow()

    total = len(tasks)
    succeeded = sum(1 for t in tasks if t.status == "SUCCEEDED")
    failed = sum(1 for t in tasks if t.status == "FAILED")
    cancelled = sum(1 for t in tasks if t.status == "CANCELLED")
    paused = sum(1 for t in tasks if t.status == "PAUSED_BUDGET")
    still_active = sum(
        1
        for t in tasks
        if t.status in ("WAITING_DEPS", "QUEUED", "CLAIMED", "SUBMITTING", "POLLING", "RETRY_WAIT")
    )

    batch.total_items = total
    batch.succeeded_items = succeeded
    batch.failed_items = failed
    batch.cancelled_items = cancelled
    batch.budget_spent_usd = sum(
        (t.estimated_cost_usd for t in tasks if t.status == "SUCCEEDED"),
        Decimal("0.000000"),
    )

    prev_status = batch.status
    if still_active > 0:
        batch.status = "CANCEL_REQUESTED" if batch.cancel_requested else "RUNNING"
        if batch.started_at is None:
            batch.started_at = utcnow()
    elif paused > 0:
        batch.status = "PAUSED_BUDGET_EXCEEDED"
    elif batch.cancel_requested:
        batch.status = "CANCELLED"
        batch.finished_at = utcnow()
    elif failed == 0 and cancelled == 0 and succeeded == total and total > 0:
        batch.status = "COMPLETED"
        batch.finished_at = utcnow()
    elif succeeded > 0 and (failed > 0 or cancelled > 0):
        batch.status = "PARTIAL_SUCCESS"
        batch.finished_at = utcnow()
    else:
        batch.status = "FAILED"
        batch.finished_at = utcnow()

    db.commit()
    db.refresh(batch)

    if batch.status != prev_status or promoted_ids:
        EVENT_BUS.publish(
            user_id=str(batch.user_id),
            episode_id=str(batch.episode_id),
            event_type="batch_status_changed",
            payload={
                "batch_run_id": str(batch.id),
                "status": batch.status,
                "current_stage": batch.current_stage,
                "total_items": batch.total_items,
                "succeeded_items": batch.succeeded_items,
                "failed_items": batch.failed_items,
                "cancelled_items": batch.cancelled_items,
            },
        )
    return batch, promoted_ids


def _record_usage_ledger(
    db: Session,
    *,
    task: AsyncTask,
    series_id: uuid.UUID,
    capability: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    media_units: Decimal = Decimal("1.0000"),
    latency_ms: int = 0,
    estimated_cost_usd: Decimal = Decimal("0.000000"),
    status: str = "succeeded",
    error_code: str | None = None,
) -> None:
    db.add(
        UsageLedger(
            trace_id=task.trace_id,
            user_id=task.user_id,
            series_id=series_id,
            episode_id=task.episode_id,
            shot_id=task.shot_id,
            batch_run_id=task.batch_run_id,
            task_id=task.id,
            credential_id=task.credential_id,
            trigger_source="pipeline_auto",
            provider=task.provider,
            model_name=task.model_name,
            capability=capability,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            media_units=media_units,
            latency_ms=latency_ms,
            estimated_cost_usd=estimated_cost_usd,
            status=status,
            error_code=error_code,
        )
    )


def _complete_shot_media_task(
    db: Session,
    *,
    task: AsyncTask,
    batch: BatchRun,
    shot: Shot,
    media_type: str,
    capability: str,
    prompt_snapshot: str,
    params: dict[str, Any],
    raw_bytes: bytes,
    mime_type: str,
    filename: str,
    latency_ms: int,
    estimated_cost_usd: Decimal,
    media_units: Decimal,
    extra_meta: dict[str, Any],
    storage: StorageBackend,
) -> GenerationCandidate:
    stored = storage.save_bytes(
        user_id=str(task.user_id),
        category=f"candidates_{media_type}",
        filename=filename,
        data=raw_bytes,
        mime_type=mime_type,
    )
    cand = GenerationCandidate(
        user_id=task.user_id,
        shot_id=shot.id,
        media_type=media_type,
        provider=task.provider,
        model_name=task.model_name,
        prompt_snapshot=prompt_snapshot,
        params_json={**params, **extra_meta},
        storage_key=stored.storage_key,
        mime_type=stored.mime_type,
        file_size_bytes=stored.size_bytes,
        status="succeeded",
        latency_ms=latency_ms,
        estimated_cost_usd=estimated_cost_usd,
        trace_id=task.trace_id,
    )
    db.add(cand)
    db.flush()

    if media_type == "image":
        shot.selected_image_candidate_id = cand.id
    elif media_type == "video":
        shot.selected_video_candidate_id = cand.id
    elif media_type == "tts":
        shot.selected_tts_candidate_id = cand.id

    task.status = "SUCCEEDED"
    task.result_candidate_id = cand.id
    task.estimated_cost_usd = estimated_cost_usd
    task.latency_ms = latency_ms
    task.error_code = None
    task.error_message = None
    task.lease_owner = None
    task.lease_expires_at = None
    task.finished_at = utcnow()

    _record_usage_ledger(
        db,
        task=task,
        series_id=batch.series_id,
        capability=capability,
        media_units=media_units,
        latency_ms=latency_ms,
        estimated_cost_usd=estimated_cost_usd,
        status="succeeded",
    )
    db.commit()

    EVENT_BUS.publish(
        user_id=str(task.user_id),
        episode_id=str(task.episode_id),
        event_type="shot_candidate_ready",
        payload={
            "batch_run_id": str(task.batch_run_id),
            "task_id": str(task.id),
            "shot_id": str(shot.id),
            "media_type": media_type,
            "candidate_id": str(cand.id),
            "storage_key": cand.storage_key,
            "latency_ms": latency_ms,
            "estimated_cost_usd": str(estimated_cost_usd),
        },
    )
    return cand


def _handle_task_failure(
    db: Session,
    *,
    task: AsyncTask,
    batch: BatchRun,
    error_code: str,
    error_message: str,
    retryable: bool,
) -> TaskExecutionOutcome:
    """Retry transient failures on the EXACT same model; never switch models silently."""
    now = utcnow()
    if retryable and task.attempt_count < task.max_attempts and not batch.cancel_requested:
        delay_sec = min(60, 2 ** task.attempt_count)
        task.status = "RETRY_WAIT"
        task.error_code = error_code
        task.error_message = error_message
        task.next_retry_at = now + timedelta(seconds=delay_sec)
        task.lease_owner = None
        task.lease_expires_at = None
        db.commit()
        EVENT_BUS.publish(
            user_id=str(task.user_id),
            episode_id=str(task.episode_id),
            event_type="task_status_changed",
            payload={
                "batch_run_id": str(task.batch_run_id),
                "task_id": str(task.id),
                "shot_id": str(task.shot_id) if task.shot_id else None,
                "status": "RETRY_WAIT",
                "attempt_count": task.attempt_count,
                "error_code": error_code,
                "error_message": error_message,
            },
        )
        return TaskExecutionOutcome(
            task_id=task.id,
            status="RETRY_WAIT",
            requeue_delay_sec=delay_sec,
        )

    # Terminal failure (partial failure tolerant: sibling shots continue unaffected)
    task.status = "FAILED"
    task.error_code = error_code
    task.error_message = error_message
    task.lease_owner = None
    task.lease_expires_at = None
    task.finished_at = now

    media_map = {
        "gen_image": ("image", "image"),
        "gen_video_i2v": ("video", "video"),
        "gen_video_2_5d": ("video", "video"),
        "gen_video_static": ("video", "video"),
        "gen_tts": ("tts", "tts"),
    }
    if task.shot_id is not None and task.task_type in media_map:
        media_type, capability = media_map[task.task_type]
        shot = db.get(Shot, task.shot_id)
        failed_cand = GenerationCandidate(
            user_id=task.user_id,
            shot_id=task.shot_id,
            media_type=media_type,
            provider=task.provider,
            model_name=task.model_name,
            prompt_snapshot=shot.visual_prompt if shot else "",
            params_json=dict(task.input_payload.get("params") or {}),
            status="failed",
            error_code=error_code,
            error_message=error_message,
            trace_id=task.trace_id,
        )
        db.add(failed_cand)
        db.flush()
        task.result_candidate_id = failed_cand.id
        _record_usage_ledger(
            db,
            task=task,
            series_id=batch.series_id,
            capability=capability,
            media_units=Decimal("0.0000"),
            status="failed",
            error_code=error_code,
        )
    else:
        _record_usage_ledger(
            db,
            task=task,
            series_id=batch.series_id,
            capability=_resolve_capability_for_task(task.task_type) or "render",
            media_units=Decimal("0.0000"),
            status="failed",
            error_code=error_code,
        )

    db.commit()
    EVENT_BUS.publish(
        user_id=str(task.user_id),
        episode_id=str(task.episode_id),
        event_type="task_status_changed",
        payload={
            "batch_run_id": str(task.batch_run_id),
            "task_id": str(task.id),
            "shot_id": str(task.shot_id) if task.shot_id else None,
            "status": "FAILED",
            "error_code": error_code,
            "error_message": error_message,
        },
    )
    _, promoted = _sync_batch_counters_and_advance(db, batch.id)
    return TaskExecutionOutcome(
        task_id=task.id,
        status="FAILED",
        next_task_ids=tuple(promoted),
    )


def execute_async_task_step(
    *,
    session_factory: sessionmaker[Session],
    task_id: uuid.UUID,
    worker_id: str | None = None,
    storage: StorageBackend | None = None,
    lease_ttl_sec: int = DEFAULT_LEASE_TTL_SEC,
    simulate_crash_after_submit: bool = False,
) -> TaskExecutionOutcome:
    """Execute one crash-safe, lease-protected step of an AsyncTask."""
    effective_worker = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
    active_storage = storage or get_storage_backend()

    with session_factory() as db:
        task, claimed_epoch = claim_task(
            db,
            task_id=task_id,
            worker_id=effective_worker,
            lease_ttl_sec=lease_ttl_sec,
        )
        if task is None:
            return TaskExecutionOutcome(
                task_id=task_id,
                status="SKIPPED",
                skipped_reason="Already terminal or actively leased by another worker.",
            )
        set_trace_id(task.trace_id)

    heartbeater = LeaseHeartbeater(
        session_factory=session_factory,
        task_id=task_id,
        worker_id=effective_worker,
        lease_epoch=claimed_epoch,
        lease_ttl_sec=lease_ttl_sec,
    )
    heartbeater.start()

    try:
        with session_factory() as db:
            task = db.get(AsyncTask, task_id)
            assert task is not None
            batch = db.get(BatchRun, task.batch_run_id)
            assert batch is not None
            params = dict((task.input_payload or {}).get("params") or {})

            # Cooperative cancellation checkpoint
            if batch.cancel_requested:
                if task.external_job_id:
                    cred = (
                        resolve_user_credential(
                            db,
                            user_id=task.user_id,
                            capability="video",
                            credential_id=task.credential_id,
                        )
                        if task.credential_id
                        else None
                    )
                    try:
                        adapter = build_provider_adapter(
                            credential=cred,
                            provider_override=task.provider,
                            model_override=task.model_name,
                        )
                        adapter.cancel_video_job(external_job_id=task.external_job_id)
                    except Exception:
                        logger.warning("Best-effort upstream cancel failed for task=%s", task.id)

                task.status = "CANCELLED"
                task.lease_owner = None
                task.lease_expires_at = None
                task.finished_at = utcnow()
                db.commit()
                _sync_batch_counters_and_advance(db, batch.id)
                return TaskExecutionOutcome(task_id=task.id, status="CANCELLED")

            # If sibling task already paused batch for budget, park cleanly without calling API
            if batch.status == "PAUSED_BUDGET_EXCEEDED" and not task.external_job_id:
                task.status = "PAUSED_BUDGET"
                task.attempt_count = max(0, task.attempt_count - 1)
                task.lease_owner = None
                task.lease_expires_at = None
                db.commit()
                return TaskExecutionOutcome(task_id=task.id, status="PAUSED_BUDGET")

            # Two-tier budget pre-check BEFORE submitting a new billable call
            # (Already-submitted external_job_id polling is never blocked so paid outputs complete!)
            if not task.external_job_id:
                est_cost = estimate_task_unit_cost(db, task)
                budget_res = check_two_tier_budget(
                    db,
                    user_id=task.user_id,
                    batch=batch,
                    estimated_cost_usd=est_cost,
                )
                if not budget_res.allowed:
                    pause_batch_for_budget_exceeded(
                        db,
                        batch=batch,
                        triggering_task=task,
                        check=budget_res,
                    )
                    return TaskExecutionOutcome(
                        task_id=task.id,
                        status="PAUSED_BUDGET",
                        skipped_reason=budget_res.message,
                    )

            # Mark batch running if still QUEUED
            if batch.status == "QUEUED":
                batch.status = "RUNNING"
                if batch.started_at is None:
                    batch.started_at = utcnow()
                db.commit()

            try:
                if task.task_type == "split_shots":
                    return _run_split_shots(db, task, batch, params)
                if task.task_type == "gen_image":
                    return _run_gen_image(db, task, batch, params, active_storage)
                if task.task_type == "gen_video_i2v":
                    return _run_gen_video_i2v(
                        db,
                        task,
                        batch,
                        params,
                        active_storage,
                        simulate_crash_after_submit=simulate_crash_after_submit,
                    )
                if task.task_type in ("gen_video_2_5d", "gen_video_static"):
                    return _run_local_video_motion(db, task, batch, params, active_storage)
                if task.task_type == "gen_tts":
                    return _run_gen_tts(db, task, batch, params, active_storage)
                if task.task_type == "gen_bgm":
                    return _run_gen_bgm(db, task, batch, params, active_storage)
                if task.task_type == "render_mp4":
                    return _run_render_mp4(db, task, batch, active_storage)

                raise ProviderError("INVALID_PARAMS", f"未知任务类型: {task.task_type}")

            except ProviderError as exc:
                return _handle_task_failure(
                    db,
                    task=task,
                    batch=batch,
                    error_code=exc.error_code,
                    error_message=exc.message,
                    retryable=exc.retryable,
                )
            except FFmpegRenderError as exc:
                return _handle_task_failure(
                    db,
                    task=task,
                    batch=batch,
                    error_code="PROVIDER_ERROR",
                    error_message=str(exc),
                    retryable=False,
                )
            except Exception as exc:
                logger.exception("Unhandled error in task_id=%s", task.id)
                return _handle_task_failure(
                    db,
                    task=task,
                    batch=batch,
                    error_code="PROVIDER_ERROR",
                    error_message=f"内部执行异常：{type(exc).__name__}: {exc}",
                    retryable=False,
                )
    finally:
        heartbeater.stop()


def _run_split_shots(
    db: Session,
    task: AsyncTask,
    batch: BatchRun,
    params: dict[str, Any],
) -> TaskExecutionOutcome:
    episode = db.get(Episode, task.episode_id)
    series = db.get(Series, batch.series_id)
    if episode is None or series is None:
        raise ProviderError("INVALID_PARAMS", "目标剧集或单集不存在。")

    cred = (
        resolve_user_credential(
            db, user_id=task.user_id, capability="text", credential_id=task.credential_id
        )
        if task.credential_id
        else None
    )
    adapter = build_provider_adapter(
        credential=cred,
        provider_override=task.provider,
        model_override=task.model_name,
    )
    continuity = build_episode_continuity_context(db, series, episode)
    result = adapter.split_episode_script(
        script_content=episode.script_content,
        continuity_context=continuity,
        params=params,
    )
    structured = result.structured_json or {}
    shot_items = structured.get("shots") or []
    created_shot_ids: list[str] = []

    for idx, item in enumerate(shot_items, start=1):
        shot = Shot(
            episode_id=episode.id,
            user_id=task.user_id,
            order_index=int(item.get("order_index", idx)),
            title=str(item.get("title", f"第{idx}镜"))[:200],
            narration_or_dialogue=str(item.get("narration_or_dialogue", "")),
            emotion=str(item.get("emotion", "neutral"))[:60],
            visual_prompt=str(item.get("visual_prompt", "")),
            camera_movement=str(item.get("camera_movement", "zoom_in"))[:120],
            motion_mode=str(item.get("motion_mode", "ken_burns_2_5d")),
            duration_sec=float(item.get("duration_sec", 3.0)),
            version=1,
        )
        db.add(shot)
        db.flush()
        created_shot_ids.append(str(shot.id))

    if structured.get("recap_summary") and not episode.recap_summary:
        episode.recap_summary = dict(structured["recap_summary"])

    task.status = "SUCCEEDED"
    task.result_json = {"created_shot_ids": created_shot_ids, "count": len(created_shot_ids)}
    task.estimated_cost_usd = result.estimated_cost_usd
    task.latency_ms = result.latency_ms
    task.lease_owner = None
    task.lease_expires_at = None
    task.finished_at = utcnow()

    _record_usage_ledger(
        db,
        task=task,
        series_id=batch.series_id,
        capability="text",
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        media_units=Decimal("1.0000"),
        latency_ms=result.latency_ms,
        estimated_cost_usd=result.estimated_cost_usd,
        status="succeeded",
    )
    db.commit()
    _, promoted = _sync_batch_counters_and_advance(db, batch.id)
    return TaskExecutionOutcome(
        task_id=task.id,
        status="SUCCEEDED",
        next_task_ids=tuple(promoted),
    )


def _run_gen_image(
    db: Session,
    task: AsyncTask,
    batch: BatchRun,
    params: dict[str, Any],
    storage: StorageBackend,
) -> TaskExecutionOutcome:
    shot = db.get(Shot, task.shot_id) if task.shot_id else None
    if shot is None:
        raise ProviderError("INVALID_PARAMS", "目标分镜不存在。")

    cred = (
        resolve_user_credential(
            db, user_id=task.user_id, capability="image", credential_id=task.credential_id
        )
        if task.credential_id
        else None
    )
    adapter = build_provider_adapter(
        credential=cred,
        provider_override=task.provider,
        model_override=task.model_name,
    )
    req_id = task.provider_request_id or f"req_{task.id}_a{task.attempt_count}"
    task.provider_request_id = req_id
    task.status = "SUBMITTING"
    db.commit()

    res = adapter.generate_image(
        prompt=shot.visual_prompt or shot.narration_or_dialogue or shot.title,
        params=params,
        provider_request_id=req_id,
    )
    _complete_shot_media_task(
        db,
        task=task,
        batch=batch,
        shot=shot,
        media_type="image",
        capability="image",
        prompt_snapshot=shot.visual_prompt,
        params=params,
        raw_bytes=res.raw_bytes,
        mime_type=res.mime_type,
        filename=res.filename,
        latency_ms=res.latency_ms,
        estimated_cost_usd=res.estimated_cost_usd,
        media_units=res.media_units,
        extra_meta=res.metadata,
        storage=storage,
    )
    _, promoted = _sync_batch_counters_and_advance(db, batch.id)
    return TaskExecutionOutcome(
        task_id=task.id,
        status="SUCCEEDED",
        next_task_ids=tuple(promoted),
    )


def _run_gen_video_i2v(
    db: Session,
    task: AsyncTask,
    batch: BatchRun,
    params: dict[str, Any],
    storage: StorageBackend,
    *,
    simulate_crash_after_submit: bool = False,
) -> TaskExecutionOutcome:
    """Two-phase external video generation: SUBMIT -> persist external_job_id -> POLL."""
    shot = db.get(Shot, task.shot_id) if task.shot_id else None
    if shot is None:
        raise ProviderError("INVALID_PARAMS", "目标分镜不存在。")

    cred = (
        resolve_user_credential(
            db, user_id=task.user_id, capability="video", credential_id=task.credential_id
        )
        if task.credential_id
        else None
    )
    adapter = build_provider_adapter(
        credential=cred,
        provider_override=task.provider,
        model_override=task.model_name,
    )

    # Phase 1: Submit external job ONLY if we don't already have an external_job_id!
    if not task.external_job_id:
        img_bytes = b""
        if shot.selected_image_candidate_id:
            img_cand = db.get(GenerationCandidate, shot.selected_image_candidate_id)
            if img_cand and img_cand.storage_key and storage.exists(img_cand.storage_key):
                img_bytes = storage.resolve_local_path(img_cand.storage_key).read_bytes()

        req_id = task.provider_request_id or f"req_{task.id}_a{task.attempt_count}"
        task.provider_request_id = req_id
        task.status = "SUBMITTING"
        db.commit()

        submission = adapter.submit_video_job(
            image_bytes=img_bytes,
            prompt=shot.visual_prompt or shot.title,
            duration_sec=shot.duration_sec,
            params=params,
            provider_request_id=req_id,
        )

        # Persist external_job_id immediately in its own atomic transaction!
        task.external_job_id = submission.external_job_id
        task.external_submitted_at = utcnow()
        task.status = "POLLING"
        task.next_poll_at = utcnow() + timedelta(seconds=2)

        if simulate_crash_after_submit:
            # Intentionally leave lease held & exit to simulate worker crash right after submit!
            db.commit()
            return TaskExecutionOutcome(
                task_id=task.id,
                status="CRASHED_SIMULATED",
                skipped_reason="Simulated worker crash after persisting external_job_id.",
            )

        task.lease_owner = None
        task.lease_expires_at = None
        db.commit()

        EVENT_BUS.publish(
            user_id=str(task.user_id),
            episode_id=str(task.episode_id),
            event_type="task_status_changed",
            payload={
                "batch_run_id": str(task.batch_run_id),
                "task_id": str(task.id),
                "shot_id": str(shot.id),
                "status": "POLLING",
                "external_job_id": task.external_job_id,
            },
        )
        return TaskExecutionOutcome(task_id=task.id, status="POLLING", requeue_delay_sec=2)

    # Phase 2: Poll existing external_job_id (crash recovery lands here -> zero double billing!)
    task.poll_count += 1
    poll_res = adapter.poll_video_job(external_job_id=task.external_job_id)

    if poll_res.state in ("pending", "running"):
        if task.poll_count >= task.max_polls:
            raise ProviderError("UPSTREAM_TIMEOUT", "外部图生视频任务轮询超时，请核对上游状态。")
        task.status = "POLLING"
        task.next_poll_at = utcnow() + timedelta(seconds=3)
        task.lease_owner = None
        task.lease_expires_at = None
        db.commit()
        return TaskExecutionOutcome(task_id=task.id, status="POLLING", requeue_delay_sec=3)

    if poll_res.state == "failed" or poll_res.media is None:
        raise ProviderError(
            poll_res.error_code or "PROVIDER_ERROR",
            poll_res.error_message or "外部图生视频任务失败。",
            retryable=False,
        )

    _complete_shot_media_task(
        db,
        task=task,
        batch=batch,
        shot=shot,
        media_type="video",
        capability="video",
        prompt_snapshot=shot.visual_prompt,
        params=params,
        raw_bytes=poll_res.media.raw_bytes,
        mime_type=poll_res.media.mime_type,
        filename=poll_res.media.filename,
        latency_ms=poll_res.media.latency_ms,
        estimated_cost_usd=poll_res.media.estimated_cost_usd,
        media_units=poll_res.media.media_units,
        extra_meta=poll_res.media.metadata,
        storage=storage,
    )
    _, promoted = _sync_batch_counters_and_advance(db, batch.id)
    return TaskExecutionOutcome(
        task_id=task.id,
        status="SUCCEEDED",
        next_task_ids=tuple(promoted),
    )


def _run_local_video_motion(
    db: Session,
    task: AsyncTask,
    batch: BatchRun,
    params: dict[str, Any],
    storage: StorageBackend,
) -> TaskExecutionOutcome:
    """Render local 2.5D Ken Burns or static MP4 clip via FFmpeg (zero model cost)."""
    started = time.perf_counter()
    shot = db.get(Shot, task.shot_id) if task.shot_id else None
    if shot is None:
        raise ProviderError("INVALID_PARAMS", "目标分镜不存在。")
    if not shot.selected_image_candidate_id:
        raise ProviderError(
            "INVALID_PARAMS",
            f"第 {shot.order_index} 镜尚未选定分镜图，无法生成动效。",
        )

    img_cand = db.get(GenerationCandidate, shot.selected_image_candidate_id)
    if img_cand is None or not img_cand.storage_key or not storage.exists(img_cand.storage_key):
        raise ProviderError("INVALID_PARAMS", f"第 {shot.order_index} 镜已选分镜图文件不存在。")

    img_path = storage.resolve_local_path(img_cand.storage_key)
    with tempfile.TemporaryDirectory(prefix="comic_25d_") as tmp_dir:
        out_mp4 = Path(tmp_dir) / f"shot_{shot.order_index}.mp4"
        if task.task_type == "gen_video_static":
            render_static_clip(
                image_path=img_path,
                output_path=out_mp4,
                duration_sec=shot.duration_sec,
            )
        else:
            render_2_5d_clip(
                image_path=img_path,
                output_path=out_mp4,
                duration_sec=shot.duration_sec,
                camera_movement=shot.camera_movement,
            )
        mp4_bytes = out_mp4.read_bytes()

    latency_ms = max(1, int((time.perf_counter() - started) * 1000))
    _complete_shot_media_task(
        db,
        task=task,
        batch=batch,
        shot=shot,
        media_type="video",
        capability="video",
        prompt_snapshot=f"{task.task_type}:{shot.camera_movement}",
        params=params,
        raw_bytes=mp4_bytes,
        mime_type="video/mp4",
        filename=f"shot_{shot.order_index}_{task.task_type}.mp4",
        latency_ms=latency_ms,
        estimated_cost_usd=Decimal("0.000000"),
        media_units=Decimal(str(round(shot.duration_sec, 2))),
        extra_meta={"motion_mode": shot.motion_mode, "camera_movement": shot.camera_movement},
        storage=storage,
    )
    _, promoted = _sync_batch_counters_and_advance(db, batch.id)
    return TaskExecutionOutcome(
        task_id=task.id,
        status="SUCCEEDED",
        next_task_ids=tuple(promoted),
    )


def _run_gen_tts(
    db: Session,
    task: AsyncTask,
    batch: BatchRun,
    params: dict[str, Any],
    storage: StorageBackend,
) -> TaskExecutionOutcome:
    shot = db.get(Shot, task.shot_id) if task.shot_id else None
    if shot is None:
        raise ProviderError("INVALID_PARAMS", "目标分镜不存在。")

    voice_id: str | None = None
    if shot.speaker_asset_id:
        speaker = db.get(Asset, shot.speaker_asset_id)
        if speaker and speaker.voice_id:
            voice_id = speaker.voice_id

    cred = (
        resolve_user_credential(
            db, user_id=task.user_id, capability="tts", credential_id=task.credential_id
        )
        if task.credential_id
        else None
    )
    adapter = build_provider_adapter(
        credential=cred,
        provider_override=task.provider,
        model_override=task.model_name,
    )
    req_id = task.provider_request_id or f"req_{task.id}_a{task.attempt_count}"
    task.provider_request_id = req_id
    task.status = "SUBMITTING"
    db.commit()

    res = adapter.generate_tts(
        text=shot.narration_or_dialogue or shot.title or "……",
        voice_id=voice_id,
        emotion=shot.emotion,
        params=params,
        provider_request_id=req_id,
    )
    _complete_shot_media_task(
        db,
        task=task,
        batch=batch,
        shot=shot,
        media_type="tts",
        capability="tts",
        prompt_snapshot=shot.narration_or_dialogue,
        params=params,
        raw_bytes=res.raw_bytes,
        mime_type=res.mime_type,
        filename=res.filename,
        latency_ms=res.latency_ms,
        estimated_cost_usd=res.estimated_cost_usd,
        media_units=res.media_units,
        extra_meta=res.metadata,
        storage=storage,
    )
    _, promoted = _sync_batch_counters_and_advance(db, batch.id)
    return TaskExecutionOutcome(
        task_id=task.id,
        status="SUCCEEDED",
        next_task_ids=tuple(promoted),
    )


def _run_gen_bgm(
    db: Session,
    task: AsyncTask,
    batch: BatchRun,
    params: dict[str, Any],
    storage: StorageBackend,
) -> TaskExecutionOutcome:
    cred = (
        resolve_user_credential(
            db, user_id=task.user_id, capability="music", credential_id=task.credential_id
        )
        if task.credential_id
        else None
    )
    adapter = build_provider_adapter(
        credential=cred,
        provider_override=task.provider,
        model_override=task.model_name,
    )
    req_id = task.provider_request_id or f"req_{task.id}_a{task.attempt_count}"
    task.provider_request_id = req_id
    task.status = "SUBMITTING"
    db.commit()

    prompt = str(params.get("prompt") or "cinematic anime battle background music")
    duration_sec = float(params.get("duration_sec", 6.0))
    res = adapter.generate_bgm(
        prompt=prompt,
        duration_sec=duration_sec,
        params=params,
        provider_request_id=req_id,
    )
    stored = storage.save_bytes(
        user_id=str(task.user_id),
        category="assets_bgm",
        filename=res.filename,
        data=res.raw_bytes,
        mime_type=res.mime_type,
    )
    bgm_asset = Asset(
        user_id=task.user_id,
        asset_type="bgm",
        name=str(params.get("name") or f"AI生成BGM-{task.trace_id[-6:]}"),
        description=prompt,
        prompt_tags=prompt,
        source="ai_generated",
        primary_storage_key=stored.storage_key,
        mime_type=stored.mime_type,
        file_size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        metadata_json=res.metadata,
    )
    db.add(bgm_asset)
    db.flush()

    if params.get("attach_to_episode_shots", True):
        shots = _select_target_shots(
            db, user_id=task.user_id, episode_id=task.episode_id, shot_ids=None
        )
        for s in shots:
            if s.bgm_asset_id is None:
                s.bgm_asset_id = bgm_asset.id

    task.status = "SUCCEEDED"
    task.result_json = {"bgm_asset_id": str(bgm_asset.id), "storage_key": stored.storage_key}
    task.estimated_cost_usd = res.estimated_cost_usd
    task.latency_ms = res.latency_ms
    task.lease_owner = None
    task.lease_expires_at = None
    task.finished_at = utcnow()

    _record_usage_ledger(
        db,
        task=task,
        series_id=batch.series_id,
        capability="music",
        media_units=res.media_units,
        latency_ms=res.latency_ms,
        estimated_cost_usd=res.estimated_cost_usd,
        status="succeeded",
    )
    db.commit()
    _, promoted = _sync_batch_counters_and_advance(db, batch.id)
    return TaskExecutionOutcome(
        task_id=task.id,
        status="SUCCEEDED",
        next_task_ids=tuple(promoted),
    )


def _run_render_mp4(
    db: Session,
    task: AsyncTask,
    batch: BatchRun,
    storage: StorageBackend,
) -> TaskExecutionOutcome:
    started = time.perf_counter()
    shots = _select_target_shots(
        db, user_id=task.user_id, episode_id=task.episode_id, shot_ids=None
    )
    if not shots:
        raise FFmpegRenderError("当前单集没有分镜，无法合成 MP4。")

    specs: list[ShotRenderSpec] = []
    manifest_shots: list[dict[str, Any]] = []
    bgm_path: Path | None = None
    bgm_asset_id_used: str | None = None

    for shot in shots:
        vid_path: Path | None = None
        img_path: Path | None = None
        tts_path: Path | None = None

        if shot.selected_video_candidate_id:
            vc = db.get(GenerationCandidate, shot.selected_video_candidate_id)
            if vc and vc.storage_key and storage.exists(vc.storage_key):
                vid_path = storage.resolve_local_path(vc.storage_key)
        if shot.selected_image_candidate_id:
            ic = db.get(GenerationCandidate, shot.selected_image_candidate_id)
            if ic and ic.storage_key and storage.exists(ic.storage_key):
                img_path = storage.resolve_local_path(ic.storage_key)
        if shot.selected_tts_candidate_id:
            tc = db.get(GenerationCandidate, shot.selected_tts_candidate_id)
            if tc and tc.storage_key and storage.exists(tc.storage_key):
                tts_path = storage.resolve_local_path(tc.storage_key)
        if bgm_path is None and shot.bgm_asset_id:
            bgm = db.get(Asset, shot.bgm_asset_id)
            if bgm and bgm.primary_storage_key and storage.exists(bgm.primary_storage_key):
                bgm_path = storage.resolve_local_path(bgm.primary_storage_key)
                bgm_asset_id_used = str(bgm.id)

        if vid_path is None and img_path is None:
            continue

        specs.append(
            ShotRenderSpec(
                order_index=shot.order_index,
                duration_sec=shot.duration_sec,
                motion_mode=shot.motion_mode,
                camera_movement=shot.camera_movement,
                subtitle_text=shot.narration_or_dialogue,
                image_path=img_path,
                video_path=vid_path,
                tts_audio_path=tts_path,
            )
        )
        manifest_shots.append(
            {
                "shot_id": str(shot.id),
                "order_index": shot.order_index,
                "motion_mode": shot.motion_mode,
                "video_candidate_id": (
                    str(shot.selected_video_candidate_id)
                    if shot.selected_video_candidate_id
                    else None
                ),
                "image_candidate_id": (
                    str(shot.selected_image_candidate_id)
                    if shot.selected_image_candidate_id
                    else None
                ),
                "tts_candidate_id": (
                    str(shot.selected_tts_candidate_id)
                    if shot.selected_tts_candidate_id
                    else None
                ),
            }
        )

    if not specs:
        raise FFmpegRenderError("没有任何分镜包含已生成的图片或视频素材，无法合成 MP4。")

    render_row = RenderExport(
        user_id=task.user_id,
        series_id=batch.series_id,
        episode_id=task.episode_id,
        batch_run_id=batch.id,
        trace_id=task.trace_id,
        status="rendering",
    )
    db.add(render_row)
    db.flush()

    with tempfile.TemporaryDirectory(prefix="comic_final_") as tmp_dir:
        out_mp4 = Path(tmp_dir) / f"episode_{task.episode_id}.mp4"
        total_duration, srt_text = compose_episode_mp4(
            specs=specs,
            output_path=out_mp4,
            bgm_path=bgm_path,
        )
        final_bytes = out_mp4.read_bytes()

    stored = storage.save_bytes(
        user_id=str(task.user_id),
        category="renders_mp4",
        filename=f"episode_{task.episode_id}.mp4",
        data=final_bytes,
        mime_type="video/mp4",
    )
    latency_ms = max(1, int((time.perf_counter() - started) * 1000))

    render_row.status = "succeeded"
    render_row.storage_key = stored.storage_key
    render_row.mime_type = "video/mp4"
    render_row.file_size_bytes = stored.size_bytes
    render_row.duration_sec = total_duration
    render_row.sha256 = stored.sha256
    render_row.manifest_json = {
        "shots": manifest_shots,
        "bgm_asset_id": bgm_asset_id_used,
        "subtitles_srt": srt_text,
    }

    task.status = "SUCCEEDED"
    task.result_render_id = render_row.id
    task.result_json = {
        "render_export_id": str(render_row.id),
        "storage_key": stored.storage_key,
        "duration_sec": total_duration,
    }
    task.latency_ms = latency_ms
    task.lease_owner = None
    task.lease_expires_at = None
    task.finished_at = utcnow()

    _record_usage_ledger(
        db,
        task=task,
        series_id=batch.series_id,
        capability="render",
        media_units=Decimal(str(total_duration)),
        latency_ms=latency_ms,
        estimated_cost_usd=Decimal("0.000000"),
        status="succeeded",
    )
    db.commit()

    EVENT_BUS.publish(
        user_id=str(task.user_id),
        episode_id=str(task.episode_id),
        event_type="render_ready",
        payload={
            "batch_run_id": str(batch.id),
            "render_export_id": str(render_row.id),
            "duration_sec": total_duration,
            "file_size_bytes": stored.size_bytes,
        },
    )
    _, promoted = _sync_batch_counters_and_advance(db, batch.id)
    return TaskExecutionOutcome(
        task_id=task.id,
        status="SUCCEEDED",
        next_task_ids=tuple(promoted),
    )


def reap_expired_leases(db: Session) -> list[uuid.UUID]:
    """Scan expired task leases and safely recover them without double-billing external APIs."""
    now = utcnow()
    expired = list(
        db.scalars(
            select(AsyncTask).where(
                AsyncTask.status.in_(("CLAIMED", "SUBMITTING", "POLLING")),
                AsyncTask.lease_expires_at.is_not(None),
                AsyncTask.lease_expires_at < now,
            )
        ).all()
    )
    requeue_ids: list[uuid.UUID] = []
    touched_batches: set[uuid.UUID] = set()

    for task in expired:
        touched_batches.add(task.batch_run_id)
        if task.recovery_count >= task.max_recoveries:
            task.status = "FAILED"
            task.error_code = "LEASE_RECOVERY_EXHAUSTED"
            task.error_message = "任务租约多次过期且已达最大恢复次数，已中止并待人工核查。"
            task.lease_owner = None
            task.lease_expires_at = None
            task.finished_at = now
            continue

        task.recovery_count += 1
        task.lease_owner = None
        task.lease_expires_at = None

        if task.external_job_id:
            # Already submitted to external provider -> resume POLLING directly, NEVER re-submit!
            task.status = "POLLING"
            task.next_poll_at = now
            requeue_ids.append(task.id)
            logger.warning(
                "Reaper recovered task=%s with existing external_job_id=%s -> POLLING",
                task.id,
                task.external_job_id,
            )
        elif task.status == "SUBMITTING" and task.provider_request_id:
            # Crashed in uncertain submit window before external_job_id -> refuse blind retry!
            task.status = "FAILED"
            task.error_code = "UNKNOWN_SUBMIT_STATE"
            task.error_message = (
                "Worker 在向外部平台提交请求后、收到 job_id 前意外失联。"
                "为防止重复扣费，系统已停止自动重发，请核对上游记录后手动重试。"
            )
            task.finished_at = now
            logger.error(
                "Reaper marked uncertain submit window task=%s as UNKNOWN_SUBMIT_STATE",
                task.id,
            )
        else:
            # Crashed while CLAIMED before external submission -> safe to re-queue
            task.status = "QUEUED"
            requeue_ids.append(task.id)
            logger.warning("Reaper recovered claimed task=%s -> QUEUED", task.id)

    db.commit()
    for batch_id in touched_batches:
        _sync_batch_counters_and_advance(db, batch_id)
    return requeue_ids


def cancel_batch_run(
    db: Session,
    *,
    batch: BatchRun,
) -> BatchRun:
    """Cooperatively cancel pending/running tasks while preserving all succeeded shots."""
    now = utcnow()
    batch.cancel_requested = True
    batch.cancelled_at = now
    if batch.status not in ("COMPLETED", "FAILED", "CANCELLED"):
        batch.status = "CANCEL_REQUESTED"

    tasks = list(
        db.scalars(select(AsyncTask).where(AsyncTask.batch_run_id == batch.id)).all()
    )
    for task in tasks:
        if task.status in ("WAITING_DEPS", "QUEUED", "RETRY_WAIT", "PAUSED_BUDGET"):
            task.status = "CANCELLED"
            task.finished_at = now
        elif task.status == "POLLING" and task.lease_owner is None:
            if task.external_job_id:
                try:
                    cred = (
                        resolve_user_credential(
                            db,
                            user_id=task.user_id,
                            capability="video",
                            credential_id=task.credential_id,
                        )
                        if task.credential_id
                        else None
                    )
                    adapter = build_provider_adapter(
                        credential=cred,
                        provider_override=task.provider,
                        model_override=task.model_name,
                    )
                    adapter.cancel_video_job(external_job_id=task.external_job_id)
                except Exception:
                    logger.warning("Best-effort cancel failed for polling task=%s", task.id)
            task.status = "CANCELLED"
            task.finished_at = now

    db.commit()
    updated_batch, _ = _sync_batch_counters_and_advance(db, batch.id)
    return updated_batch


def retry_single_task(
    db: Session,
    *,
    task: AsyncTask,
    override_params: dict[str, Any] | None = None,
) -> AsyncTask:
    """Reset a single FAILED/CANCELLED shot task for retry without touching siblings."""
    if task.status not in ("FAILED", "CANCELLED"):
        raise ValueError(f"当前状态 {task.status} 不支持重试，仅支持 FAILED 或 CANCELLED 任务。")

    batch = db.get(BatchRun, task.batch_run_id)
    if batch is None:
        raise ValueError("所属批次不存在。")

    if override_params:
        payload = dict(task.input_payload or {})
        merged_params = {**dict(payload.get("params") or {}), **override_params}
        payload["params"] = merged_params
        task.input_payload = payload

    task.status = "QUEUED"
    task.attempt_count = 0
    task.recovery_count = 0
    task.poll_count = 0
    task.lease_owner = None
    task.lease_expires_at = None
    task.provider_request_id = None
    task.external_job_id = None
    task.external_submitted_at = None
    task.error_code = None
    task.error_message = None
    task.finished_at = None

    batch.cancel_requested = False
    batch.status = "RUNNING"
    batch.finished_at = None
    db.commit()
    db.refresh(task)
    return task

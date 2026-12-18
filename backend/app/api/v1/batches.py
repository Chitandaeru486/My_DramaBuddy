from __future__ import annotations

import json
import uuid
from collections import deque
from collections.abc import AsyncGenerator

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_current_user, get_storage
from app.db.models import AsyncTask, BatchRun, Episode, User
from app.db.session import SessionLocal, get_db
from app.providers.errors import ProviderError
from app.schemas.batch import (
    AsyncTaskResponse,
    BatchResumeBudgetRequest,
    BatchRunCreateRequest,
    BatchRunResponse,
    TaskRetryRequest,
)
from app.services.budget_guard import resume_paused_budget_batch
from app.services.event_bus import EVENT_BUS
from app.services.storage import StorageBackend
from app.services.task_engine import (
    cancel_batch_run,
    create_batch_run,
    execute_async_task_step,
    retry_single_task,
)
from app.workers.tasks import dispatch_task_ids

router = APIRouter(tags=["batches-async"])


def _get_owned_episode(db: Session, user: User, episode_id: uuid.UUID) -> Episode:
    ep = db.scalar(
        select(Episode).where(
            Episode.id == episode_id,
            Episode.user_id == user.id,
            Episode.deleted_at.is_(None),
        )
    )
    if ep is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="单集不存在。")
    return ep


def _get_owned_batch(db: Session, user: User, batch_id: uuid.UUID) -> BatchRun:
    batch = db.scalar(
        select(BatchRun).where(
            BatchRun.id == batch_id,
            BatchRun.user_id == user.id,
        )
    )
    if batch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="异步批次任务不存在。")
    return batch


def _to_batch_response(db: Session, batch: BatchRun) -> BatchRunResponse:
    tasks = list(
        db.scalars(
            select(AsyncTask)
            .where(AsyncTask.batch_run_id == batch.id)
            .order_by(AsyncTask.stage_order.asc(), AsyncTask.created_at.asc())
        ).all()
    )
    resp = BatchRunResponse.model_validate(batch)
    resp.tasks = [AsyncTaskResponse.model_validate(t) for t in tasks]
    return resp


def _drain_tasks_inline(
    *,
    session_factory: sessionmaker[Session],
    initial_task_ids: list[uuid.UUID],
    storage: StorageBackend,
    max_steps: int = 200,
) -> None:
    """Drain queued/polling/retryable tasks inline (dev/test convenience mode)."""
    queue: deque[uuid.UUID] = deque(initial_task_ids)
    steps = 0
    while queue and steps < max_steps:
        steps += 1
        tid = queue.popleft()
        outcome = execute_async_task_step(
            session_factory=session_factory,
            task_id=tid,
            worker_id="inline-dev-worker",
            storage=storage,
        )
        if outcome.requeue_delay_sec is not None:
            queue.append(tid)
        for nxt in outcome.next_task_ids:
            queue.append(nxt)


def _session_factory_from_db(db: Session) -> sessionmaker[Session]:
    bind = db.get_bind()
    if bind is None:
        return SessionLocal
    return sessionmaker(bind=bind, autoflush=False, autocommit=False, expire_on_commit=False)


@router.post(
    "/episodes/{episode_id}/batches",
    response_model=BatchRunResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def start_batch_run(
    episode_id: uuid.UUID,
    payload: BatchRunCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    storage: StorageBackend = Depends(get_storage),
) -> BatchRunResponse:
    episode = _get_owned_episode(db, current_user, episode_id)
    try:
        batch, queued_ids = create_batch_run(
            db,
            user_id=current_user.id,
            episode=episode,
            run_type=payload.run_type,
            shot_ids=payload.shot_ids,
            credential_map=payload.credential_map,
            params=payload.params,
            shot_params_override=payload.shot_params_override,
            budget_limit_usd=payload.budget_limit_usd,
            client_request_id=payload.client_request_id,
        )
    except (ValueError, ProviderError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    if queued_ids:
        if payload.execute_inline:
            _drain_tasks_inline(
                session_factory=_session_factory_from_db(db),
                initial_task_ids=queued_ids,
                storage=storage,
            )
            db.expire_all()
            batch = _get_owned_batch(db, current_user, batch.id)
        else:
            dispatch_task_ids(queued_ids)

    return _to_batch_response(db, batch)


@router.get("/episodes/{episode_id}/batches", response_model=list[BatchRunResponse])
def list_episode_batches(
    episode_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[BatchRunResponse]:
    episode = _get_owned_episode(db, current_user, episode_id)
    batches = db.scalars(
        select(BatchRun)
        .where(BatchRun.episode_id == episode.id, BatchRun.user_id == current_user.id)
        .order_by(BatchRun.created_at.desc())
    ).all()
    return [_to_batch_response(db, b) for b in batches]


@router.get("/batches/{batch_id}", response_model=BatchRunResponse)
def get_batch_run(
    batch_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BatchRunResponse:
    batch = _get_owned_batch(db, current_user, batch_id)
    return _to_batch_response(db, batch)


@router.post("/batches/{batch_id}/cancel", response_model=BatchRunResponse)
def cancel_batch(
    batch_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BatchRunResponse:
    batch = _get_owned_batch(db, current_user, batch_id)
    updated = cancel_batch_run(db, batch=batch)
    return _to_batch_response(db, updated)


@router.post("/batches/{batch_id}/resume-budget", response_model=BatchRunResponse)
def resume_budget_batch(
    batch_id: uuid.UUID,
    payload: BatchResumeBudgetRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    storage: StorageBackend = Depends(get_storage),
) -> BatchRunResponse:
    batch = _get_owned_batch(db, current_user, batch_id)
    try:
        updated, resumed_ids = resume_paused_budget_batch(
            db,
            batch=batch,
            user_id=current_user.id,
            extra_batch_budget_usd=payload.extra_batch_budget_usd,
            extra_daily_budget_usd=payload.extra_daily_budget_usd,
            extra_monthly_budget_usd=payload.extra_monthly_budget_usd,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    if resumed_ids:
        if payload.execute_inline:
            _drain_tasks_inline(
                session_factory=_session_factory_from_db(db),
                initial_task_ids=resumed_ids,
                storage=storage,
            )
            db.expire_all()
            updated = _get_owned_batch(db, current_user, batch.id)
        else:
            dispatch_task_ids(resumed_ids)

    return _to_batch_response(db, updated)


@router.post("/tasks/{task_id}/retry", response_model=AsyncTaskResponse)
def retry_task(
    task_id: uuid.UUID,
    payload: TaskRetryRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    storage: StorageBackend = Depends(get_storage),
) -> AsyncTaskResponse:
    req = payload or TaskRetryRequest()
    task = db.scalar(
        select(AsyncTask).where(AsyncTask.id == task_id, AsyncTask.user_id == current_user.id)
    )
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="子任务不存在。")

    try:
        reset_task = retry_single_task(
            db,
            task=task,
            override_params=req.override_params or None,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    if req.execute_inline:
        _drain_tasks_inline(
            session_factory=_session_factory_from_db(db),
            initial_task_ids=[reset_task.id],
            storage=storage,
        )
        db.expire_all()
        refreshed = db.get(AsyncTask, reset_task.id)
        assert refreshed is not None
        reset_task = refreshed
    else:
        dispatch_task_ids([reset_task.id])

    return AsyncTaskResponse.model_validate(reset_task)


@router.get("/episodes/{episode_id}/events")
async def stream_episode_events(
    episode_id: uuid.UUID,
    include_recent: bool = Query(default=True),
    max_events: int | None = Query(default=None, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> StreamingResponse:
    episode = _get_owned_episode(db, current_user, episode_id)

    async def _sse_generator() -> AsyncGenerator[str, None]:
        async for evt in EVENT_BUS.subscribe(
            user_id=str(current_user.id),
            episode_id=str(episode.id),
            include_recent=include_recent,
            max_events=max_events,
        ):
            event_name = evt["event"]
            data_str = json.dumps(evt, ensure_ascii=False)
            yield f"event: {event_name}\ndata: {data_str}\n\n"

    return StreamingResponse(
        _sse_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

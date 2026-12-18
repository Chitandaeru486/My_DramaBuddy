from __future__ import annotations

import json
import queue
import threading
import uuid
from collections.abc import Iterator

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.agent.orchestrator import AgentGuardrailConfig, run_agent_turn
from app.api.deps import get_current_user
from app.core.trace import get_trace_id, set_trace_id
from app.db.models import AgentMessage, AgentThread, Episode, User
from app.db.session import SessionLocal, get_db
from app.schemas.agent import (
    AgentChatRequest,
    AgentChatResponse,
    AgentMessageResponse,
    AgentThreadCreateRequest,
    AgentThreadResponse,
)

router = APIRouter(tags=["agent-copilot"])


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


def _get_owned_thread(db: Session, user: User, thread_id: uuid.UUID) -> AgentThread:
    thread = db.scalar(
        select(AgentThread).where(
            AgentThread.id == thread_id,
            AgentThread.user_id == user.id,
        )
    )
    if thread is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent 会话不存在。")
    return thread


@router.post(
    "/episodes/{episode_id}/agent/threads",
    response_model=AgentThreadResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_agent_thread(
    episode_id: uuid.UUID,
    payload: AgentThreadCreateRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AgentThreadResponse:
    ep = _get_owned_episode(db, current_user, episode_id)
    req = payload or AgentThreadCreateRequest()
    thread = AgentThread(
        user_id=current_user.id,
        series_id=ep.series_id,
        episode_id=ep.id,
        title=req.title.strip(),
    )
    db.add(thread)
    db.commit()
    db.refresh(thread)
    return AgentThreadResponse.model_validate(thread)


@router.get("/episodes/{episode_id}/agent/threads", response_model=list[AgentThreadResponse])
def list_episode_threads(
    episode_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[AgentThreadResponse]:
    ep = _get_owned_episode(db, current_user, episode_id)
    threads = db.scalars(
        select(AgentThread)
        .where(AgentThread.episode_id == ep.id, AgentThread.user_id == current_user.id)
        .order_by(AgentThread.updated_at.desc())
    ).all()
    return [AgentThreadResponse.model_validate(t) for t in threads]


@router.get("/agent/threads/{thread_id}/messages", response_model=list[AgentMessageResponse])
def list_thread_messages(
    thread_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[AgentMessageResponse]:
    thread = _get_owned_thread(db, current_user, thread_id)
    msgs = db.scalars(
        select(AgentMessage)
        .where(AgentMessage.thread_id == thread.id, AgentMessage.user_id == current_user.id)
        .order_by(AgentMessage.created_at.asc(), AgentMessage.step_index.asc())
    ).all()
    return [AgentMessageResponse.model_validate(m) for m in msgs]


@router.post("/agent/threads/{thread_id}/chat", response_model=AgentChatResponse)
def agent_chat(
    thread_id: uuid.UUID,
    payload: AgentChatRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AgentChatResponse:
    thread = _get_owned_thread(db, current_user, thread_id)
    episode = _get_owned_episode(db, current_user, thread.episode_id)
    guardrails = AgentGuardrailConfig(
        max_steps=payload.max_steps,
        max_consecutive_tool_errors=payload.max_consecutive_tool_errors,
        turn_timeout_sec=payload.turn_timeout_sec,
    )
    result = run_agent_turn(
        db,
        thread=thread,
        episode=episode,
        user_input=payload.message,
        credential_id=payload.credential_id,
        guardrails=guardrails,
    )
    return AgentChatResponse(
        thread_id=result.thread_id,
        trace_id=result.trace_id,
        assistant_message=result.assistant_message,
        steps_executed=result.steps_executed,
        guardrail_triggered=result.guardrail_triggered,
        created_proposal_ids=result.created_proposal_ids,
        created_approval_ids=result.created_approval_ids,
    )


@router.post("/agent/threads/{thread_id}/chat/stream")
def agent_chat_stream(
    thread_id: uuid.UUID,
    payload: AgentChatRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> StreamingResponse:
    thread = _get_owned_thread(db, current_user, thread_id)
    episode = _get_owned_episode(db, current_user, thread.episode_id)
    guardrails = AgentGuardrailConfig(
        max_steps=payload.max_steps,
        max_consecutive_tool_errors=payload.max_consecutive_tool_errors,
        turn_timeout_sec=payload.turn_timeout_sec,
    )
    trace_id = get_trace_id()
    bind = db.get_bind()
    factory = (
        sessionmaker(bind=bind, autoflush=False, autocommit=False, expire_on_commit=False)
        if bind is not None
        else SessionLocal
    )
    evt_queue: queue.Queue[dict | None] = queue.Queue()
    target_thread_id = thread.id
    target_episode_id = episode.id

    def _worker() -> None:
        set_trace_id(trace_id)
        try:
            with factory() as worker_db:
                t_row = worker_db.get(AgentThread, target_thread_id)
                e_row = worker_db.get(Episode, target_episode_id)
                if t_row is None or e_row is None:
                    return
                run_agent_turn(
                    worker_db,
                    thread=t_row,
                    episode=e_row,
                    user_input=payload.message,
                    credential_id=payload.credential_id,
                    guardrails=guardrails,
                    on_event=evt_queue.put,
                )
        finally:
            evt_queue.put(None)

    threading.Thread(target=_worker, daemon=True).start()

    def _event_stream() -> Iterator[str]:
        while True:
            evt = evt_queue.get()
            if evt is None:
                break
            name = evt["event"]
            body = json.dumps(evt["data"], ensure_ascii=False)
            yield f"event: {name}\ndata: {body}\n\n"

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

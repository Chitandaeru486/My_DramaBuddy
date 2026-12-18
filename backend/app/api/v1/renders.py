from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_storage
from app.db.models import Episode, RenderExport, User
from app.db.session import get_db
from app.schemas.batch import RenderExportResponse
from app.services.media_streaming import build_media_stream_response
from app.services.storage import StorageBackend

router = APIRouter(tags=["renders"])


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


def _get_owned_render(db: Session, user: User, render_id: uuid.UUID) -> RenderExport:
    render = db.scalar(
        select(RenderExport).where(
            RenderExport.id == render_id,
            RenderExport.user_id == user.id,
        )
    )
    if render is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="成片合成记录不存在。")
    return render


@router.get("/episodes/{episode_id}/renders", response_model=list[RenderExportResponse])
def list_episode_renders(
    episode_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[RenderExportResponse]:
    episode = _get_owned_episode(db, current_user, episode_id)
    items = db.scalars(
        select(RenderExport)
        .where(RenderExport.episode_id == episode.id, RenderExport.user_id == current_user.id)
        .order_by(RenderExport.created_at.desc())
    ).all()
    return [RenderExportResponse.model_validate(item) for item in items]


@router.get("/renders/{render_id}", response_model=RenderExportResponse)
def get_render(
    render_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> RenderExportResponse:
    render = _get_owned_render(db, current_user, render_id)
    return RenderExportResponse.model_validate(render)


@router.get("/renders/{render_id}/file")
def stream_render_mp4(
    render_id: uuid.UUID,
    request: Request,
    download: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    storage: StorageBackend = Depends(get_storage),
) -> Response:
    render = _get_owned_render(db, current_user, render_id)
    if not render.storage_key:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="成片 MP4 尚未生成或文件不存在。",
        )
    try:
        file_path = storage.resolve_local_path(render.storage_key)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="成片 MP4 文件已丢失。",
        ) from exc

    return build_media_stream_response(
        path=file_path,
        request=request,
        mime_type=render.mime_type,
        download=download,
        filename=f"episode_{render.episode_id}.mp4",
    )

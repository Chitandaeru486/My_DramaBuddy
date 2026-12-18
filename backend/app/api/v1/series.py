from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.trace import get_trace_id
from app.db.base import utcnow
from app.db.models import DraftRevision, Episode, Series, User
from app.db.session import get_db
from app.schemas.series import (
    ContinuityContextResponse,
    DraftRevisionResponse,
    EpisodeCreateRequest,
    EpisodeResponse,
    EpisodeUpdateRequest,
    SeriesCreateRequest,
    SeriesResponse,
    SeriesUpdateRequest,
)
from app.services.episode_memory import build_episode_continuity_context

router = APIRouter(tags=["series-episodes"])


def _episode_snapshot(episode: Episode) -> dict[str, Any]:
    return {
        "title": episode.title,
        "script_content": episode.script_content,
        "workflow_mode": episode.workflow_mode,
        "recap_summary": episode.recap_summary,
        "character_state_snapshot": episode.character_state_snapshot,
        "status": episode.status,
    }


def _get_owned_series(db: Session, user: User, series_id: uuid.UUID) -> Series:
    series = db.scalar(
        select(Series).where(
            Series.id == series_id,
            Series.user_id == user.id,
            Series.deleted_at.is_(None),
        )
    )
    if series is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="剧集项目不存在。")
    return series


def _get_owned_episode(db: Session, user: User, episode_id: uuid.UUID) -> Episode:
    episode = db.scalar(
        select(Episode).where(
            Episode.id == episode_id,
            Episode.user_id == user.id,
            Episode.deleted_at.is_(None),
        )
    )
    if episode is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="单集不存在。")
    return episode


def _to_series_response(db: Session, series: Series) -> SeriesResponse:
    ep_count = (
        db.scalar(
            select(func.count(Episode.id)).where(
                Episode.series_id == series.id,
                Episode.deleted_at.is_(None),
            )
        )
        or 0
    )
    resp = SeriesResponse.model_validate(series)
    resp.episode_count = int(ep_count)
    return resp


@router.post("/series", response_model=SeriesResponse, status_code=status.HTTP_201_CREATED)
def create_series(
    payload: SeriesCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> SeriesResponse:
    series = Series(
        user_id=current_user.id,
        title=payload.title.strip(),
        synopsis=payload.synopsis,
        genre=payload.genre.strip(),
        visual_style_preset=payload.visual_style_preset.strip(),
        default_workflow_mode=payload.default_workflow_mode,
    )
    db.add(series)
    db.commit()
    db.refresh(series)
    return _to_series_response(db, series)


@router.get("/series", response_model=list[SeriesResponse])
def list_series(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[SeriesResponse]:
    items = db.scalars(
        select(Series)
        .where(Series.user_id == current_user.id, Series.deleted_at.is_(None))
        .order_by(Series.updated_at.desc())
    ).all()
    if not items:
        return []

    series_ids = [s.id for s in items]
    counts = dict(
        db.execute(
            select(Episode.series_id, func.count(Episode.id))
            .where(Episode.series_id.in_(series_ids), Episode.deleted_at.is_(None))
            .group_by(Episode.series_id)
        ).all()
    )
    result: list[SeriesResponse] = []
    for s in items:
        resp = SeriesResponse.model_validate(s)
        resp.episode_count = int(counts.get(s.id, 0))
        result.append(resp)
    return result


@router.get("/series/{series_id}", response_model=SeriesResponse)
def get_series(
    series_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> SeriesResponse:
    series = _get_owned_series(db, current_user, series_id)
    return _to_series_response(db, series)


@router.patch("/series/{series_id}", response_model=SeriesResponse)
def update_series(
    series_id: uuid.UUID,
    payload: SeriesUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> SeriesResponse:
    series = _get_owned_series(db, current_user, series_id)
    if payload.title is not None:
        series.title = payload.title.strip()
    if payload.synopsis is not None:
        series.synopsis = payload.synopsis
    if payload.genre is not None:
        series.genre = payload.genre.strip()
    if payload.visual_style_preset is not None:
        series.visual_style_preset = payload.visual_style_preset.strip()
    if payload.default_workflow_mode is not None:
        series.default_workflow_mode = payload.default_workflow_mode
    if payload.status is not None:
        series.status = payload.status
    db.commit()
    db.refresh(series)
    return _to_series_response(db, series)


@router.delete("/series/{series_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_series(
    series_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    series = _get_owned_series(db, current_user, series_id)
    series.deleted_at = utcnow()
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/series/{series_id}/episodes",
    response_model=EpisodeResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_episode(
    series_id: uuid.UUID,
    payload: EpisodeCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> EpisodeResponse:
    series = _get_owned_series(db, current_user, series_id)

    episode_number = payload.episode_number
    if episode_number is None:
        max_num = (
            db.scalar(
                select(func.max(Episode.episode_number)).where(
                    Episode.series_id == series.id,
                    Episode.deleted_at.is_(None),
                )
            )
            or 0
        )
        episode_number = int(max_num) + 1
    else:
        conflict = db.scalar(
            select(Episode).where(
                Episode.series_id == series.id,
                Episode.episode_number == episode_number,
                Episode.deleted_at.is_(None),
            )
        )
        if conflict is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"第 {episode_number} 集已存在。",
            )

    episode = Episode(
        series_id=series.id,
        user_id=current_user.id,
        episode_number=episode_number,
        title=payload.title.strip(),
        script_content=payload.script_content,
        workflow_mode=payload.workflow_mode or series.default_workflow_mode,
        recap_summary=payload.recap_summary,
        character_state_snapshot=payload.character_state_snapshot,
        version=1,
    )
    db.add(episode)
    db.flush()

    db.add(
        DraftRevision(
            user_id=current_user.id,
            target_type="episode",
            target_id=episode.id,
            version_number=1,
            snapshot_json=_episode_snapshot(episode),
            change_summary="初始化创建单集",
            change_source="manual_ui",
            trace_id=get_trace_id(),
        )
    )
    db.commit()
    db.refresh(episode)
    return EpisodeResponse.model_validate(episode)


@router.get("/series/{series_id}/episodes", response_model=list[EpisodeResponse])
def list_episodes(
    series_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[EpisodeResponse]:
    series = _get_owned_series(db, current_user, series_id)
    episodes = db.scalars(
        select(Episode)
        .where(Episode.series_id == series.id, Episode.deleted_at.is_(None))
        .order_by(Episode.episode_number.asc())
    ).all()
    return [EpisodeResponse.model_validate(ep) for ep in episodes]


@router.get("/episodes/{episode_id}", response_model=EpisodeResponse)
def get_episode(
    episode_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> EpisodeResponse:
    episode = _get_owned_episode(db, current_user, episode_id)
    return EpisodeResponse.model_validate(episode)


@router.get("/episodes/{episode_id}/continuity-context", response_model=ContinuityContextResponse)
def get_episode_continuity_context(
    episode_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ContinuityContextResponse:
    episode = _get_owned_episode(db, current_user, episode_id)
    series = _get_owned_series(db, current_user, episode.series_id)
    ctx = build_episode_continuity_context(db, series, episode)
    return ContinuityContextResponse(**ctx)


@router.patch("/episodes/{episode_id}", response_model=EpisodeResponse)
def update_episode(
    episode_id: uuid.UUID,
    payload: EpisodeUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> EpisodeResponse:
    episode = _get_owned_episode(db, current_user, episode_id)
    if payload.expected_version is not None and episode.version != payload.expected_version:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "OPTIMISTIC_LOCK_CONFLICT",
                "message": "剧集草稿已被更新，请刷新后重试。",
                "expected_version": payload.expected_version,
                "current_version": episode.version,
            },
        )

    if payload.title is not None:
        episode.title = payload.title.strip()
    if payload.script_content is not None:
        episode.script_content = payload.script_content
    if payload.workflow_mode is not None:
        episode.workflow_mode = payload.workflow_mode
    if payload.recap_summary is not None:
        episode.recap_summary = payload.recap_summary
    if payload.character_state_snapshot is not None:
        episode.character_state_snapshot = payload.character_state_snapshot
    if payload.status is not None:
        episode.status = payload.status

    episode.version += 1
    db.add(
        DraftRevision(
            user_id=current_user.id,
            target_type="episode",
            target_id=episode.id,
            version_number=episode.version,
            snapshot_json=_episode_snapshot(episode),
            change_summary=payload.change_summary,
            change_source="manual_ui",
            trace_id=get_trace_id(),
        )
    )
    db.commit()
    db.refresh(episode)
    return EpisodeResponse.model_validate(episode)


@router.delete("/episodes/{episode_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_episode(
    episode_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    episode = _get_owned_episode(db, current_user, episode_id)
    episode.deleted_at = utcnow()
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/episodes/{episode_id}/revisions", response_model=list[DraftRevisionResponse])
def list_episode_revisions(
    episode_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[DraftRevisionResponse]:
    episode = _get_owned_episode(db, current_user, episode_id)
    revs = db.scalars(
        select(DraftRevision)
        .where(
            DraftRevision.user_id == current_user.id,
            DraftRevision.target_type == "episode",
            DraftRevision.target_id == episode.id,
        )
        .order_by(DraftRevision.version_number.desc())
    ).all()
    return [DraftRevisionResponse.model_validate(r) for r in revs]


@router.post("/episodes/{episode_id}/rollback/{revision_id}", response_model=EpisodeResponse)
def rollback_episode_revision(
    episode_id: uuid.UUID,
    revision_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> EpisodeResponse:
    episode = _get_owned_episode(db, current_user, episode_id)
    rev = db.scalar(
        select(DraftRevision).where(
            DraftRevision.id == revision_id,
            DraftRevision.user_id == current_user.id,
            DraftRevision.target_type == "episode",
            DraftRevision.target_id == episode.id,
        )
    )
    if rev is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标历史版本不存在。")

    snap = rev.snapshot_json
    episode.title = str(snap.get("title", episode.title))
    episode.script_content = str(snap.get("script_content", episode.script_content))
    episode.workflow_mode = str(snap.get("workflow_mode", episode.workflow_mode))
    episode.recap_summary = dict(snap.get("recap_summary", {}))
    episode.character_state_snapshot = list(snap.get("character_state_snapshot", []))
    episode.status = str(snap.get("status", episode.status))
    episode.version += 1

    db.add(
        DraftRevision(
            user_id=current_user.id,
            target_type="episode",
            target_id=episode.id,
            version_number=episode.version,
            snapshot_json=_episode_snapshot(episode),
            change_summary=f"回滚至版本 v{rev.version_number}",
            change_source="rollback",
            trace_id=get_trace_id(),
        )
    )
    db.commit()
    db.refresh(episode)
    return EpisodeResponse.model_validate(episode)

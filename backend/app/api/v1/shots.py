from __future__ import annotations

import json
import uuid
from decimal import Decimal
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_storage
from app.core.config import get_settings
from app.core.trace import get_trace_id
from app.db.base import utcnow
from app.db.models import (
    Asset,
    AssetReference,
    DraftRevision,
    Episode,
    GenerationCandidate,
    Shot,
    UsageLedger,
    User,
)
from app.db.session import get_db
from app.schemas.series import DraftRevisionResponse
from app.schemas.shot import (
    CandidateCreateRequest,
    CandidateMediaType,
    CandidateResponse,
    ShotCreateRequest,
    ShotResponse,
    ShotUpdateRequest,
)
from app.services.media_streaming import build_media_stream_response
from app.services.storage import StorageBackend

router = APIRouter(tags=["shots-candidates"])

_MEDIA_CAPABILITY_MAP = {
    "image": "image",
    "video": "video",
    "tts": "tts",
    "bgm": "music",
    "sfx": "music",
}


def _shot_snapshot(shot: Shot) -> dict[str, Any]:
    return {
        "order_index": shot.order_index,
        "title": shot.title,
        "narration_or_dialogue": shot.narration_or_dialogue,
        "speaker_asset_id": str(shot.speaker_asset_id) if shot.speaker_asset_id else None,
        "emotion": shot.emotion,
        "visual_prompt": shot.visual_prompt,
        "camera_movement": shot.camera_movement,
        "motion_mode": shot.motion_mode,
        "duration_sec": shot.duration_sec,
        "bgm_asset_id": str(shot.bgm_asset_id) if shot.bgm_asset_id else None,
    }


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


def _get_owned_shot(db: Session, user: User, shot_id: uuid.UUID) -> Shot:
    shot = db.scalar(
        select(Shot).where(
            Shot.id == shot_id,
            Shot.user_id == user.id,
            Shot.deleted_at.is_(None),
        )
    )
    if shot is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="分镜不存在。")
    return shot


def _get_owned_candidate(
    db: Session,
    user: User,
    candidate_id: uuid.UUID,
    *,
    include_deleted: bool = False,
) -> GenerationCandidate:
    stmt = select(GenerationCandidate).where(
        GenerationCandidate.id == candidate_id,
        GenerationCandidate.user_id == user.id,
    )
    if not include_deleted:
        stmt = stmt.where(GenerationCandidate.deleted_at.is_(None))
    cand = db.scalar(stmt)
    if cand is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="生成候选版本不存在。")
    return cand


def _verify_owned_asset(db: Session, user: User, asset_id: uuid.UUID | None) -> Asset | None:
    if asset_id is None:
        return None
    asset = db.scalar(
        select(Asset).where(
            Asset.id == asset_id,
            Asset.user_id == user.id,
            Asset.deleted_at.is_(None),
        )
    )
    if asset is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="引用的资产不存在。")
    return asset


def _sync_shot_asset_refs(db: Session, user: User, episode: Episode, shot: Shot) -> None:
    db.execute(
        delete(AssetReference).where(
            AssetReference.user_id == user.id,
            AssetReference.shot_id == shot.id,
        )
    )
    if shot.speaker_asset_id is not None:
        db.add(
            AssetReference(
                user_id=user.id,
                asset_id=shot.speaker_asset_id,
                series_id=episode.series_id,
                episode_id=episode.id,
                shot_id=shot.id,
                usage_role="character",
            )
        )
    if shot.bgm_asset_id is not None:
        db.add(
            AssetReference(
                user_id=user.id,
                asset_id=shot.bgm_asset_id,
                series_id=episode.series_id,
                episode_id=episode.id,
                shot_id=shot.id,
                usage_role="bgm",
            )
        )


def _apply_candidate_selection(shot: Shot, candidate: GenerationCandidate) -> None:
    if candidate.media_type == "image":
        shot.selected_image_candidate_id = candidate.id
    elif candidate.media_type == "video":
        shot.selected_video_candidate_id = candidate.id
    elif candidate.media_type == "tts":
        shot.selected_tts_candidate_id = candidate.id


@router.post(
    "/episodes/{episode_id}/shots",
    response_model=ShotResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_shot(
    episode_id: uuid.UUID,
    payload: ShotCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ShotResponse:
    episode = _get_owned_episode(db, current_user, episode_id)
    _verify_owned_asset(db, current_user, payload.speaker_asset_id)
    _verify_owned_asset(db, current_user, payload.bgm_asset_id)

    order_index = payload.order_index
    if order_index is None:
        max_order = (
            db.scalar(
                select(func.max(Shot.order_index)).where(
                    Shot.episode_id == episode.id,
                    Shot.deleted_at.is_(None),
                )
            )
            or 0
        )
        order_index = int(max_order) + 1

    shot = Shot(
        episode_id=episode.id,
        user_id=current_user.id,
        order_index=order_index,
        title=payload.title.strip(),
        narration_or_dialogue=payload.narration_or_dialogue,
        speaker_asset_id=payload.speaker_asset_id,
        emotion=payload.emotion.strip(),
        visual_prompt=payload.visual_prompt,
        camera_movement=payload.camera_movement.strip(),
        motion_mode=payload.motion_mode,
        duration_sec=payload.duration_sec,
        bgm_asset_id=payload.bgm_asset_id,
        is_user_edited=False,
        version=1,
    )
    db.add(shot)
    db.flush()

    _sync_shot_asset_refs(db, current_user, episode, shot)
    db.add(
        DraftRevision(
            user_id=current_user.id,
            target_type="shot",
            target_id=shot.id,
            version_number=1,
            snapshot_json=_shot_snapshot(shot),
            change_summary="初始化创建分镜",
            change_source="manual_ui",
            trace_id=get_trace_id(),
        )
    )
    db.commit()
    db.refresh(shot)
    return ShotResponse.model_validate(shot)


@router.get("/episodes/{episode_id}/shots", response_model=list[ShotResponse])
def list_shots(
    episode_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ShotResponse]:
    episode = _get_owned_episode(db, current_user, episode_id)
    shots = db.scalars(
        select(Shot)
        .where(Shot.episode_id == episode.id, Shot.deleted_at.is_(None))
        .order_by(Shot.order_index.asc(), Shot.created_at.asc())
    ).all()
    return [ShotResponse.model_validate(s) for s in shots]


@router.get("/shots/{shot_id}", response_model=ShotResponse)
def get_shot(
    shot_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ShotResponse:
    shot = _get_owned_shot(db, current_user, shot_id)
    return ShotResponse.model_validate(shot)


@router.patch("/shots/{shot_id}", response_model=ShotResponse)
def update_shot(
    shot_id: uuid.UUID,
    payload: ShotUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ShotResponse:
    shot = _get_owned_shot(db, current_user, shot_id)
    episode = _get_owned_episode(db, current_user, shot.episode_id)

    if payload.expected_version is not None and shot.version != payload.expected_version:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "OPTIMISTIC_LOCK_CONFLICT",
                "message": "分镜已被更新，请刷新后重试。",
                "expected_version": payload.expected_version,
                "current_version": shot.version,
            },
        )

    fields_set = payload.model_fields_set
    if "speaker_asset_id" in fields_set:
        _verify_owned_asset(db, current_user, payload.speaker_asset_id)
        shot.speaker_asset_id = payload.speaker_asset_id
    if "bgm_asset_id" in fields_set:
        _verify_owned_asset(db, current_user, payload.bgm_asset_id)
        shot.bgm_asset_id = payload.bgm_asset_id

    if payload.order_index is not None:
        shot.order_index = payload.order_index
    if payload.title is not None:
        shot.title = payload.title.strip()
    if payload.narration_or_dialogue is not None:
        shot.narration_or_dialogue = payload.narration_or_dialogue
    if payload.emotion is not None:
        shot.emotion = payload.emotion.strip()
    if payload.visual_prompt is not None:
        shot.visual_prompt = payload.visual_prompt
    if payload.camera_movement is not None:
        shot.camera_movement = payload.camera_movement.strip()
    if payload.motion_mode is not None:
        shot.motion_mode = payload.motion_mode
    if payload.duration_sec is not None:
        shot.duration_sec = payload.duration_sec

    shot.is_user_edited = True
    shot.version += 1

    _sync_shot_asset_refs(db, current_user, episode, shot)
    db.add(
        DraftRevision(
            user_id=current_user.id,
            target_type="shot",
            target_id=shot.id,
            version_number=shot.version,
            snapshot_json=_shot_snapshot(shot),
            change_summary=payload.change_summary,
            change_source="manual_ui",
            trace_id=get_trace_id(),
        )
    )
    db.commit()
    db.refresh(shot)
    return ShotResponse.model_validate(shot)


@router.delete("/shots/{shot_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_shot(
    shot_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    shot = _get_owned_shot(db, current_user, shot_id)
    db.execute(
        delete(AssetReference).where(
            AssetReference.user_id == current_user.id,
            AssetReference.shot_id == shot.id,
        )
    )
    shot.deleted_at = utcnow()
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/shots/{shot_id}/revisions", response_model=list[DraftRevisionResponse])
def list_shot_revisions(
    shot_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[DraftRevisionResponse]:
    shot = _get_owned_shot(db, current_user, shot_id)
    revs = db.scalars(
        select(DraftRevision)
        .where(
            DraftRevision.user_id == current_user.id,
            DraftRevision.target_type == "shot",
            DraftRevision.target_id == shot.id,
        )
        .order_by(DraftRevision.version_number.desc())
    ).all()
    return [DraftRevisionResponse.model_validate(r) for r in revs]


@router.post("/shots/{shot_id}/rollback/{revision_id}", response_model=ShotResponse)
def rollback_shot_revision(
    shot_id: uuid.UUID,
    revision_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ShotResponse:
    shot = _get_owned_shot(db, current_user, shot_id)
    episode = _get_owned_episode(db, current_user, shot.episode_id)
    rev = db.scalar(
        select(DraftRevision).where(
            DraftRevision.id == revision_id,
            DraftRevision.user_id == current_user.id,
            DraftRevision.target_type == "shot",
            DraftRevision.target_id == shot.id,
        )
    )
    if rev is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标历史版本不存在。")

    snap = rev.snapshot_json
    shot.order_index = int(snap.get("order_index", shot.order_index))
    shot.title = str(snap.get("title", shot.title))
    shot.narration_or_dialogue = str(snap.get("narration_or_dialogue", shot.narration_or_dialogue))
    shot.emotion = str(snap.get("emotion", shot.emotion))
    shot.visual_prompt = str(snap.get("visual_prompt", shot.visual_prompt))
    shot.camera_movement = str(snap.get("camera_movement", shot.camera_movement))
    shot.motion_mode = str(snap.get("motion_mode", shot.motion_mode))
    shot.duration_sec = float(snap.get("duration_sec", shot.duration_sec))
    speaker_val = snap.get("speaker_asset_id")
    bgm_val = snap.get("bgm_asset_id")
    shot.speaker_asset_id = uuid.UUID(speaker_val) if speaker_val else None
    shot.bgm_asset_id = uuid.UUID(bgm_val) if bgm_val else None
    shot.version += 1

    _sync_shot_asset_refs(db, current_user, episode, shot)
    db.add(
        DraftRevision(
            user_id=current_user.id,
            target_type="shot",
            target_id=shot.id,
            version_number=shot.version,
            snapshot_json=_shot_snapshot(shot),
            change_summary=f"回滚至版本 v{rev.version_number}",
            change_source="rollback",
            trace_id=get_trace_id(),
        )
    )
    db.commit()
    db.refresh(shot)
    return ShotResponse.model_validate(shot)


@router.post(
    "/shots/{shot_id}/candidates",
    response_model=CandidateResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_shot_candidate(
    shot_id: uuid.UUID,
    payload: CandidateCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CandidateResponse:
    shot = _get_owned_shot(db, current_user, shot_id)
    episode = _get_owned_episode(db, current_user, shot.episode_id)
    trace_id = get_trace_id()

    candidate = GenerationCandidate(
        user_id=current_user.id,
        shot_id=shot.id,
        media_type=payload.media_type,
        provider=payload.provider.strip(),
        model_name=payload.model_name.strip(),
        prompt_snapshot=payload.prompt_snapshot,
        params_json=payload.params_json,
        status=payload.status,
        error_code=payload.error_code,
        error_message=payload.error_message,
        latency_ms=payload.latency_ms,
        estimated_cost_usd=payload.estimated_cost_usd,
        trace_id=trace_id,
    )
    db.add(candidate)
    db.flush()

    if payload.auto_select and candidate.status == "succeeded":
        _apply_candidate_selection(shot, candidate)

    if payload.estimated_cost_usd > Decimal("0") or payload.latency_ms is not None:
        db.add(
            UsageLedger(
                trace_id=trace_id,
                user_id=current_user.id,
                series_id=episode.series_id,
                episode_id=episode.id,
                shot_id=shot.id,
                trigger_source="manual_ui",
                provider=candidate.provider,
                model_name=candidate.model_name,
                capability=_MEDIA_CAPABILITY_MAP[payload.media_type],
                media_units=Decimal("1.0000"),
                latency_ms=payload.latency_ms or 0,
                estimated_cost_usd=payload.estimated_cost_usd,
                status="succeeded" if candidate.status == "succeeded" else "failed",
                error_code=payload.error_code,
            )
        )

    db.commit()
    db.refresh(candidate)
    return CandidateResponse.model_validate(candidate)


@router.post(
    "/shots/{shot_id}/candidates/upload",
    response_model=CandidateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_shot_candidate(
    shot_id: uuid.UUID,
    media_type: CandidateMediaType = Form(...),
    provider: str = Form(default="user_uploaded"),
    model_name: str = Form(default="manual"),
    prompt_snapshot: str = Form(default=""),
    params_json: str = Form(default="{}"),
    auto_select: bool = Form(default=True),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    storage: StorageBackend = Depends(get_storage),
) -> CandidateResponse:
    shot = _get_owned_shot(db, current_user, shot_id)
    settings = get_settings()
    raw = await file.read()
    if len(raw) == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="上传文件不能为空。")
    if len(raw) > settings.max_upload_size_mb * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"文件超过限制（最大 {settings.max_upload_size_mb} MB）。",
        )

    try:
        parsed_params = json.loads(params_json) if params_json else {}
        if not isinstance(parsed_params, dict):
            raise ValueError("params_json must be a JSON object")
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="params_json 必须是合法 JSON 对象。",
        ) from exc

    stored = storage.save_bytes(
        user_id=str(current_user.id),
        category=f"candidates_{media_type}",
        filename=file.filename or f"{media_type}.bin",
        data=raw,
        mime_type=file.content_type,
    )

    candidate = GenerationCandidate(
        user_id=current_user.id,
        shot_id=shot.id,
        media_type=media_type,
        provider=provider.strip(),
        model_name=model_name.strip(),
        prompt_snapshot=prompt_snapshot,
        params_json=parsed_params,
        storage_key=stored.storage_key,
        mime_type=stored.mime_type,
        file_size_bytes=stored.size_bytes,
        status="succeeded",
        trace_id=get_trace_id(),
    )
    db.add(candidate)
    db.flush()
    if auto_select:
        _apply_candidate_selection(shot, candidate)
    db.commit()
    db.refresh(candidate)
    return CandidateResponse.model_validate(candidate)


@router.get("/shots/{shot_id}/candidates", response_model=list[CandidateResponse])
def list_shot_candidates(
    shot_id: uuid.UUID,
    media_type: CandidateMediaType | None = None,
    include_deleted: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[CandidateResponse]:
    shot = _get_owned_shot(db, current_user, shot_id)
    stmt = select(GenerationCandidate).where(
        GenerationCandidate.shot_id == shot.id,
        GenerationCandidate.user_id == current_user.id,
    )
    if media_type:
        stmt = stmt.where(GenerationCandidate.media_type == media_type)
    if not include_deleted:
        stmt = stmt.where(GenerationCandidate.deleted_at.is_(None))
    stmt = stmt.order_by(GenerationCandidate.created_at.desc())
    cands = db.scalars(stmt).all()
    return [CandidateResponse.model_validate(c) for c in cands]


@router.post("/shots/{shot_id}/candidates/{candidate_id}/select", response_model=ShotResponse)
def select_shot_candidate(
    shot_id: uuid.UUID,
    candidate_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ShotResponse:
    shot = _get_owned_shot(db, current_user, shot_id)
    cand = _get_owned_candidate(db, current_user, candidate_id)
    if cand.shot_id != shot.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该候选版本不属于当前分镜。",
        )
    if cand.status != "succeeded":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="只能选用状态为 succeeded 的候选版本。",
        )

    _apply_candidate_selection(shot, cand)
    db.commit()
    db.refresh(shot)
    return ShotResponse.model_validate(shot)


@router.get("/candidates/{candidate_id}/file")
def stream_candidate_file(
    candidate_id: uuid.UUID,
    request: Request,
    download: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    storage: StorageBackend = Depends(get_storage),
) -> Response:
    cand = _get_owned_candidate(db, current_user, candidate_id)
    if not cand.storage_key:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="该候选版本没有媒体文件。",
        )
    try:
        file_path = storage.resolve_local_path(cand.storage_key)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="媒体文件已丢失。",
        ) from exc

    return build_media_stream_response(
        path=file_path,
        request=request,
        mime_type=cand.mime_type,
        download=download,
        filename=file_path.name,
    )


@router.delete("/candidates/{candidate_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_candidate(
    candidate_id: uuid.UUID,
    hard_delete: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    storage: StorageBackend = Depends(get_storage),
) -> Response:
    cand = _get_owned_candidate(db, current_user, candidate_id, include_deleted=hard_delete)

    # Clear active selection on parent shot if pointing to this candidate
    if cand.shot_id is not None:
        shot = db.get(Shot, cand.shot_id)
        if shot is not None and shot.user_id == current_user.id:
            if shot.selected_image_candidate_id == cand.id:
                shot.selected_image_candidate_id = None
            if shot.selected_video_candidate_id == cand.id:
                shot.selected_video_candidate_id = None
            if shot.selected_tts_candidate_id == cand.id:
                shot.selected_tts_candidate_id = None

    if hard_delete:
        if cand.storage_key:
            storage.delete(cand.storage_key)
        db.delete(cand)
    else:
        cand.deleted_at = utcnow()

    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

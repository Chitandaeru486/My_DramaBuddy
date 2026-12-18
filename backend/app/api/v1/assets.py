from __future__ import annotations

import uuid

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
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_storage
from app.core.config import get_settings
from app.db.base import utcnow
from app.db.models import Asset, AssetReference, Episode, Series, Shot, User
from app.db.session import get_db
from app.schemas.asset import (
    AssetCreateRequest,
    AssetReferenceCreateRequest,
    AssetReferenceResponse,
    AssetResponse,
    AssetType,
    AssetUpdateRequest,
)
from app.services.media_streaming import build_media_stream_response
from app.services.storage import StorageBackend

router = APIRouter(prefix="/assets", tags=["assets"])


def _get_owned_asset(db: Session, user: User, asset_id: uuid.UUID) -> Asset:
    asset = db.scalar(
        select(Asset).where(
            Asset.id == asset_id,
            Asset.user_id == user.id,
            Asset.deleted_at.is_(None),
        )
    )
    if asset is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="资产不存在。")
    return asset


def _to_asset_response(db: Session, asset: Asset) -> AssetResponse:
    ref_count = (
        db.scalar(
            select(func.count(AssetReference.id)).where(
                AssetReference.asset_id == asset.id,
                AssetReference.user_id == asset.user_id,
            )
        )
        or 0
    )
    data = AssetResponse.model_validate(asset)
    data.reference_count = int(ref_count)
    return data


@router.post("", response_model=AssetResponse, status_code=status.HTTP_201_CREATED)
def create_asset(
    payload: AssetCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AssetResponse:
    asset = Asset(
        user_id=current_user.id,
        asset_type=payload.asset_type,
        name=payload.name.strip(),
        description=payload.description,
        prompt_tags=payload.prompt_tags,
        voice_id=payload.voice_id,
        source=payload.source,
        metadata_json=payload.metadata_json,
    )
    db.add(asset)
    db.commit()
    db.refresh(asset)
    return _to_asset_response(db, asset)


@router.post("/upload", response_model=AssetResponse, status_code=status.HTTP_201_CREATED)
async def upload_asset_file(
    asset_type: AssetType = Form(...),
    name: str = Form(..., min_length=1, max_length=150),
    description: str = Form(default=""),
    prompt_tags: str = Form(default=""),
    voice_id: str | None = Form(default=None),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    storage: StorageBackend = Depends(get_storage),
) -> AssetResponse:
    settings = get_settings()
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    raw = await file.read()
    if len(raw) == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="上传文件不能为空。")
    if len(raw) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"文件超过限制（最大 {settings.max_upload_size_mb} MB）。",
        )

    stored = storage.save_bytes(
        user_id=str(current_user.id),
        category=f"assets_{asset_type}",
        filename=file.filename or f"{asset_type}.bin",
        data=raw,
        mime_type=file.content_type,
    )

    asset = Asset(
        user_id=current_user.id,
        asset_type=asset_type,
        name=name.strip(),
        description=description,
        prompt_tags=prompt_tags,
        voice_id=voice_id,
        source="user_uploaded",
        primary_storage_key=stored.storage_key,
        mime_type=stored.mime_type,
        file_size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        metadata_json={"original_filename": file.filename or ""},
    )
    db.add(asset)
    db.commit()
    db.refresh(asset)
    return _to_asset_response(db, asset)


@router.get("", response_model=list[AssetResponse])
def list_assets(
    asset_type: AssetType | None = None,
    q: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[AssetResponse]:
    stmt = select(Asset).where(
        Asset.user_id == current_user.id,
        Asset.deleted_at.is_(None),
    )
    if asset_type:
        stmt = stmt.where(Asset.asset_type == asset_type)
    if q:
        like_term = f"%{q.strip()}%"
        stmt = stmt.where(Asset.name.ilike(like_term) | Asset.description.ilike(like_term))
    stmt = stmt.order_by(Asset.created_at.desc())
    assets = db.scalars(stmt).all()
    if not assets:
        return []

    asset_ids = [a.id for a in assets]
    counts = dict(
        db.execute(
            select(AssetReference.asset_id, func.count(AssetReference.id))
            .where(
                AssetReference.user_id == current_user.id,
                AssetReference.asset_id.in_(asset_ids),
            )
            .group_by(AssetReference.asset_id)
        ).all()
    )
    responses: list[AssetResponse] = []
    for asset in assets:
        item = AssetResponse.model_validate(asset)
        item.reference_count = int(counts.get(asset.id, 0))
        responses.append(item)
    return responses


@router.get("/{asset_id}", response_model=AssetResponse)
def get_asset(
    asset_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AssetResponse:
    asset = _get_owned_asset(db, current_user, asset_id)
    return _to_asset_response(db, asset)


@router.patch("/{asset_id}", response_model=AssetResponse)
def update_asset(
    asset_id: uuid.UUID,
    payload: AssetUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AssetResponse:
    asset = _get_owned_asset(db, current_user, asset_id)
    if payload.name is not None:
        asset.name = payload.name.strip()
    if payload.description is not None:
        asset.description = payload.description
    if payload.prompt_tags is not None:
        asset.prompt_tags = payload.prompt_tags
    if payload.voice_id is not None:
        asset.voice_id = payload.voice_id
    if payload.metadata_json is not None:
        asset.metadata_json = payload.metadata_json
    db.commit()
    db.refresh(asset)
    return _to_asset_response(db, asset)


@router.get("/{asset_id}/file")
def stream_asset_file(
    asset_id: uuid.UUID,
    request: Request,
    download: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    storage: StorageBackend = Depends(get_storage),
) -> Response:
    asset = _get_owned_asset(db, current_user, asset_id)
    if not asset.primary_storage_key:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="该资产没有关联媒体文件。",
        )
    try:
        file_path = storage.resolve_local_path(asset.primary_storage_key)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="媒体文件已丢失。",
        ) from exc

    original_name = str(asset.metadata_json.get("original_filename") or "") or file_path.name
    return build_media_stream_response(
        path=file_path,
        request=request,
        mime_type=asset.mime_type,
        download=download,
        filename=original_name,
    )


@router.post(
    "/{asset_id}/references",
    response_model=AssetReferenceResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_asset_reference(
    asset_id: uuid.UUID,
    payload: AssetReferenceCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AssetReferenceResponse:
    asset = _get_owned_asset(db, current_user, asset_id)
    if not any([payload.series_id, payload.episode_id, payload.shot_id]):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="必须至少指定 series_id、episode_id 或 shot_id 之一。",
        )

    if payload.series_id is not None:
        series = db.scalar(
            select(Series).where(
                Series.id == payload.series_id,
                Series.user_id == current_user.id,
                Series.deleted_at.is_(None),
            )
        )
        if series is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标剧集不存在。")

    if payload.episode_id is not None:
        episode = db.scalar(
            select(Episode).where(
                Episode.id == payload.episode_id,
                Episode.user_id == current_user.id,
                Episode.deleted_at.is_(None),
            )
        )
        if episode is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标单集不存在。")

    if payload.shot_id is not None:
        shot = db.scalar(
            select(Shot).where(
                Shot.id == payload.shot_id,
                Shot.user_id == current_user.id,
                Shot.deleted_at.is_(None),
            )
        )
        if shot is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标分镜不存在。")

    ref = AssetReference(
        user_id=current_user.id,
        asset_id=asset.id,
        series_id=payload.series_id,
        episode_id=payload.episode_id,
        shot_id=payload.shot_id,
        usage_role=payload.usage_role,
    )
    db.add(ref)
    db.commit()
    db.refresh(ref)
    return AssetReferenceResponse.model_validate(ref)


@router.delete("/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_asset(
    asset_id: uuid.UUID,
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    asset = _get_owned_asset(db, current_user, asset_id)
    refs = db.scalars(
        select(AssetReference).where(
            AssetReference.asset_id == asset.id,
            AssetReference.user_id == current_user.id,
        )
    ).all()

    if refs and not force:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ASSET_IN_USE_REQUIRES_CONFIRMATION",
                "message": "该跨项目资产正被剧集/分镜引用，删除需人工二次确认（传 force=true）。",
                "reference_count": len(refs),
                "references": [
                    {
                        "series_id": str(r.series_id) if r.series_id else None,
                        "episode_id": str(r.episode_id) if r.episode_id else None,
                        "shot_id": str(r.shot_id) if r.shot_id else None,
                        "usage_role": r.usage_role,
                    }
                    for r in refs
                ],
            },
        )

    for r in refs:
        db.delete(r)
    asset.deleted_at = utcnow()
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

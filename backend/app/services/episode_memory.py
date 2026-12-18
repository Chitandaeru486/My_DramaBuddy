from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Asset, AssetReference, Episode, Series


def build_episode_continuity_context(
    db: Session,
    series: Series,
    episode: Episode,
) -> dict[str, Any]:
    """Assemble structured multi-episode continuity context without RAG."""
    prev_episodes = db.scalars(
        select(Episode)
        .where(
            Episode.series_id == series.id,
            Episode.user_id == series.user_id,
            Episode.deleted_at.is_(None),
            Episode.episode_number < episode.episode_number,
        )
        .order_by(Episode.episode_number.asc())
    ).all()

    previous_recaps: list[dict[str, Any]] = []
    latest_character_states: list[dict[str, Any]] = []
    for prev in prev_episodes:
        previous_recaps.append(
            {
                "episode_id": str(prev.id),
                "episode_number": prev.episode_number,
                "title": prev.title,
                "recap_summary": prev.recap_summary or {},
            }
        )
        if prev.character_state_snapshot:
            latest_character_states = prev.character_state_snapshot

    # Bound reusable assets for this series
    asset_ids = db.scalars(
        select(AssetReference.asset_id)
        .where(
            AssetReference.user_id == series.user_id,
            AssetReference.series_id == series.id,
        )
        .distinct()
    ).all()

    bound_assets: list[dict[str, Any]] = []
    if asset_ids:
        assets = db.scalars(
            select(Asset)
            .where(
                Asset.id.in_(asset_ids),
                Asset.user_id == series.user_id,
                Asset.deleted_at.is_(None),
            )
            .order_by(Asset.asset_type.asc(), Asset.name.asc())
        ).all()
        bound_assets = [
            {
                "asset_id": str(a.id),
                "asset_type": a.asset_type,
                "name": a.name,
                "description": a.description,
                "prompt_tags": a.prompt_tags,
                "voice_id": a.voice_id,
                "primary_storage_key": a.primary_storage_key,
            }
            for a in assets
        ]

    return {
        "series_id": str(series.id),
        "series_title": series.title,
        "visual_style_preset": series.visual_style_preset,
        "current_episode_id": str(episode.id),
        "current_episode_number": episode.episode_number,
        "previous_episode_recaps": previous_recaps,
        "latest_character_states": latest_character_states,
        "bound_assets": bound_assets,
    }

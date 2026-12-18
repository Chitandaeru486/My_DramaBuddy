"""Phase 2 async orchestration, task leases, and render export tables.

Revision ID: 0002_phase2_async_orchestration
Revises: 0001_phase1_core_domain
Create Date: 2026-12-18 14:25:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_phase2_async_orchestration"
down_revision: str | None = "0001_phase1_core_domain"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB_COMPAT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "batch_runs",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "series_id",
            sa.Uuid(),
            sa.ForeignKey("series.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "episode_id",
            sa.Uuid(),
            sa.ForeignKey("episodes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("run_type", sa.String(length=40), nullable=False),
        sa.Column("workflow_mode", sa.String(length=30), nullable=False),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("current_stage", sa.String(length=40), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("budget_limit_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("budget_spent_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("budget_extra_approved_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("total_items", sa.Integer(), nullable=False),
        sa.Column("succeeded_items", sa.Integer(), nullable=False),
        sa.Column("failed_items", sa.Integer(), nullable=False),
        sa.Column("cancelled_items", sa.Integer(), nullable=False),
        sa.Column("config_json", JSONB_COMPAT, nullable=False),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_batch_runs_trace_id", "batch_runs", ["trace_id"])
    op.create_index("ix_batch_runs_user_id", "batch_runs", ["user_id"])
    op.create_index("ix_batch_runs_episode_id", "batch_runs", ["episode_id"])
    op.create_index("ix_batch_runs_user_episode", "batch_runs", ["user_id", "episode_id"])
    op.create_index("ix_batch_runs_status", "batch_runs", ["status"])

    op.create_table(
        "async_tasks",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "batch_run_id",
            sa.Uuid(),
            sa.ForeignKey("batch_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "episode_id",
            sa.Uuid(),
            sa.ForeignKey("episodes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "shot_id",
            sa.Uuid(),
            sa.ForeignKey("shots.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("stage_name", sa.String(length=40), nullable=False),
        sa.Column("stage_order", sa.Integer(), nullable=False),
        sa.Column("task_type", sa.String(length=40), nullable=False),
        sa.Column("idempotency_key", sa.String(length=180), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column(
            "credential_id",
            sa.Uuid(),
            sa.ForeignKey("model_credentials.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("provider", sa.String(length=50), nullable=False),
        sa.Column("model_name", sa.String(length=120), nullable=False),
        sa.Column("input_payload", JSONB_COMPAT, nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("recovery_count", sa.Integer(), nullable=False),
        sa.Column("max_recoveries", sa.Integer(), nullable=False),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_owner", sa.String(length=120), nullable=True),
        sa.Column("lease_epoch", sa.Integer(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provider_request_id", sa.String(length=180), nullable=True),
        sa.Column("external_job_id", sa.String(length=200), nullable=True),
        sa.Column("external_submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("poll_count", sa.Integer(), nullable=False),
        sa.Column("max_polls", sa.Integer(), nullable=False),
        sa.Column("next_poll_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result_candidate_id", sa.Uuid(), nullable=True),
        sa.Column("result_render_id", sa.Uuid(), nullable=True),
        sa.Column("result_json", JSONB_COMPAT, nullable=False),
        sa.Column("estimated_cost_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(length=60), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_async_tasks_batch_run_id", "async_tasks", ["batch_run_id"])
    op.create_index("ix_async_tasks_trace_id", "async_tasks", ["trace_id"])
    op.create_index("ix_async_tasks_user_id", "async_tasks", ["user_id"])
    op.create_index("ix_async_tasks_episode_id", "async_tasks", ["episode_id"])
    op.create_index("ix_async_tasks_shot_id", "async_tasks", ["shot_id"])
    op.create_index(
        "ix_async_tasks_idempotency_key",
        "async_tasks",
        ["idempotency_key"],
        unique=True,
    )
    op.create_index("ix_async_tasks_batch_stage", "async_tasks", ["batch_run_id", "stage_order"])
    op.create_index(
        "ix_async_tasks_status_lease",
        "async_tasks",
        ["status", "lease_expires_at"],
    )

    op.create_table(
        "render_exports",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "series_id",
            sa.Uuid(),
            sa.ForeignKey("series.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "episode_id",
            sa.Uuid(),
            sa.ForeignKey("episodes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "batch_run_id",
            sa.Uuid(),
            sa.ForeignKey("batch_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("storage_key", sa.String(length=500), nullable=True),
        sa.Column("mime_type", sa.String(length=120), nullable=False),
        sa.Column("file_size_bytes", sa.Integer(), nullable=True),
        sa.Column("duration_sec", sa.Float(), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("manifest_json", JSONB_COMPAT, nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_render_exports_user_id", "render_exports", ["user_id"])
    op.create_index("ix_render_exports_episode_id", "render_exports", ["episode_id"])
    op.create_index("ix_render_exports_trace_id", "render_exports", ["trace_id"])
    op.create_index("ix_render_exports_user_episode", "render_exports", ["user_id", "episode_id"])


def downgrade() -> None:
    op.drop_table("render_exports")
    op.drop_table("async_tasks")
    op.drop_table("batch_runs")

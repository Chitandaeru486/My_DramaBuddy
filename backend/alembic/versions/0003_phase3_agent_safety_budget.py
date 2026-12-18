"""Phase 3 agent threads, change proposals, HITL approvals, and budget pause metadata.

Revision ID: 0003_phase3_agent_safety_budget
Revises: 0002_phase2_async_orchestration
Create Date: 2026-12-18 14:38:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_phase3_agent_safety_budget"
down_revision: str | None = "0002_phase2_async_orchestration"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB_COMPAT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    with op.batch_alter_table("budget_policies") as batch_op:
        batch_op.add_column(
            sa.Column(
                "daily_extra_approved_usd",
                sa.Numeric(12, 6),
                nullable=False,
                server_default="0.000000",
            )
        )
        batch_op.add_column(
            sa.Column("daily_extra_approved_date", sa.String(length=10), nullable=True)
        )

    with op.batch_alter_table("batch_runs") as batch_op:
        batch_op.add_column(
            sa.Column("pause_detail_json", JSONB_COMPAT, nullable=False, server_default="{}")
        )

    op.create_table(
        "agent_threads",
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
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_agent_threads_user_id", "agent_threads", ["user_id"])
    op.create_index("ix_agent_threads_episode_id", "agent_threads", ["episode_id"])
    op.create_index("ix_agent_threads_user_episode", "agent_threads", ["user_id", "episode_id"])

    op.create_table(
        "agent_messages",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "thread_id",
            sa.Uuid(),
            sa.ForeignKey("agent_threads.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("tool_name", sa.String(length=80), nullable=True),
        sa.Column("tool_args_json", JSONB_COMPAT, nullable=False),
        sa.Column("tool_result_json", JSONB_COMPAT, nullable=False),
        sa.Column("step_index", sa.Integer(), nullable=False),
        sa.Column("guardrail_event", sa.String(length=60), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_agent_messages_thread_id", "agent_messages", ["thread_id"])
    op.create_index("ix_agent_messages_user_id", "agent_messages", ["user_id"])
    op.create_index("ix_agent_messages_trace_id", "agent_messages", ["trace_id"])
    op.create_index(
        "ix_agent_messages_thread_created",
        "agent_messages",
        ["thread_id", "created_at"],
    )

    op.create_table(
        "agent_change_proposals",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "thread_id",
            sa.Uuid(),
            sa.ForeignKey("agent_threads.id", ondelete="SET NULL"),
            nullable=True,
        ),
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
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column("summary", sa.String(length=300), nullable=False),
        sa.Column("target_scope", sa.String(length=40), nullable=False),
        sa.Column("base_versions_json", JSONB_COMPAT, nullable=False),
        sa.Column("diff_payload_json", JSONB_COMPAT, nullable=False),
        sa.Column(
            "has_user_edited_overwrite",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejection_reason", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_agent_change_proposals_user_id", "agent_change_proposals", ["user_id"])
    op.create_index(
        "ix_agent_change_proposals_episode_id",
        "agent_change_proposals",
        ["episode_id"],
    )
    op.create_index("ix_agent_change_proposals_trace_id", "agent_change_proposals", ["trace_id"])
    op.create_index(
        "ix_proposals_user_episode",
        "agent_change_proposals",
        ["user_id", "episode_id"],
    )

    op.create_table(
        "approval_requests",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column(
            "thread_id",
            sa.Uuid(),
            sa.ForeignKey("agent_threads.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "episode_id",
            sa.Uuid(),
            sa.ForeignKey("episodes.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("action_type", sa.String(length=60), nullable=False),
        sa.Column("risk_level", sa.String(length=10), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("impact_summary_json", JSONB_COMPAT, nullable=False),
        sa.Column("estimated_cost_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("action_payload_json", JSONB_COMPAT, nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("decision_note", sa.String(length=300), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("executed_result_json", JSONB_COMPAT, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_approval_requests_user_id", "approval_requests", ["user_id"])
    op.create_index("ix_approval_requests_trace_id", "approval_requests", ["trace_id"])
    op.create_index("ix_approval_requests_episode_id", "approval_requests", ["episode_id"])
    op.create_index("ix_approvals_user_status", "approval_requests", ["user_id", "status"])


def downgrade() -> None:
    op.drop_table("approval_requests")
    op.drop_table("agent_change_proposals")
    op.drop_table("agent_messages")
    op.drop_table("agent_threads")

    with op.batch_alter_table("batch_runs") as batch_op:
        batch_op.drop_column("pause_detail_json")

    with op.batch_alter_table("budget_policies") as batch_op:
        batch_op.drop_column("daily_extra_approved_date")
        batch_op.drop_column("daily_extra_approved_usd")

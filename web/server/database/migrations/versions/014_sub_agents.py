"""Add sub_agent_groups and sub_agent_runs.

Revision ID: 014_sub_agents
Revises: 013_design_components
Create Date: 2026-12-31
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "014_sub_agents"
down_revision: Union[str, Sequence[str], None] = "013_design_components"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    tables = sa.inspect(op.get_bind()).get_table_names()
    if "sub_agent_groups" not in tables:
        op.create_table(
            "sub_agent_groups",
            sa.Column("id", sa.String(), nullable=False),
            sa.Column("session_id", sa.String(), nullable=False),
            sa.Column("user_id", sa.String(), nullable=True),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("prompt", sa.Text(), nullable=False),
            sa.Column("overrides", sa.Text(), nullable=False),
            sa.Column("status", sa.String(), nullable=False),
            sa.Column("reply", sa.Text(), nullable=True),
            sa.Column("created_at", sa.String(), nullable=False),
            sa.Column("posted_at", sa.String(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_sub_agent_groups_session", "sub_agent_groups", ["session_id"])
    if "sub_agent_runs" not in tables:
        op.create_table(
            "sub_agent_runs",
            sa.Column("seq", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("id", sa.String(), nullable=False, unique=True),
            sa.Column("group_id", sa.String(), nullable=False),
            sa.Column("child_session_id", sa.String(), nullable=True),
            sa.Column("job_id", sa.String(), nullable=True),
            sa.Column("name", sa.String(), nullable=False),
            sa.Column("task", sa.Text(), nullable=False),
            sa.Column("status", sa.String(), nullable=False),
            sa.Column("current", sa.String(), nullable=True),
            sa.Column("summary", sa.Text(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("tool_calls", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("started_at", sa.String(), nullable=True),
            sa.Column("finished_at", sa.String(), nullable=True),
            sa.PrimaryKeyConstraint("seq"),
        )
        op.create_index("ix_sub_agent_runs_group", "sub_agent_runs", ["group_id"])
        op.create_index("ix_sub_agent_runs_child", "sub_agent_runs", ["child_session_id"])


def downgrade() -> None:
    op.drop_table("sub_agent_runs")
    op.drop_table("sub_agent_groups")

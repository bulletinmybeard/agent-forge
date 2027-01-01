"""Add browser_runs and browser_steps.

Revision ID: 015_browser_runs
Revises: 014_sub_agents
Create Date: 2026-12-31
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "015_browser_runs"
down_revision: Union[str, Sequence[str], None] = "014_sub_agents"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    tables = sa.inspect(op.get_bind()).get_table_names()
    if "browser_runs" not in tables:
        op.create_table(
            "browser_runs",
            sa.Column("seq", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("id", sa.String(), nullable=False, unique=True),
            sa.Column("session_id", sa.String(), nullable=False),
            sa.Column("machine", sa.String(), nullable=False),
            sa.Column("start_url", sa.Text(), nullable=False),
            sa.Column("status", sa.String(), nullable=False),
            sa.Column("verdict", sa.String(), nullable=True),
            sa.Column("summary", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.String(), nullable=False),
            sa.Column("finished_at", sa.String(), nullable=True),
            sa.PrimaryKeyConstraint("seq"),
        )
        op.create_index("ix_browser_runs_session", "browser_runs", ["session_id"])
    if "browser_steps" not in tables:
        op.create_table(
            "browser_steps",
            sa.Column("seq", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("id", sa.String(), nullable=False, unique=True),
            sa.Column("run_id", sa.String(), nullable=False),
            sa.Column("number", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(), nullable=False),
            sa.Column("detail", sa.Text(), nullable=False),
            sa.Column("ok", sa.Boolean(), nullable=False),
            sa.Column("url", sa.Text(), nullable=False),
            sa.Column("elapsed_ms", sa.Integer(), nullable=False),
            sa.Column("picture", sa.String(), nullable=True),
            sa.PrimaryKeyConstraint("seq"),
        )
        op.create_index("ix_browser_steps_run", "browser_steps", ["run_id"])


def downgrade() -> None:
    op.drop_table("browser_steps")
    op.drop_table("browser_runs")

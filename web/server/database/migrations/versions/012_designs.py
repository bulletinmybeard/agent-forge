"""Add designs and design_versions (pages built by @design).

Revision ID: 012_designs
Revises: 011_session_effort
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "012_designs"
down_revision: Union[str, Sequence[str], None] = "011_session_effort"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    tables = sa.inspect(op.get_bind()).get_table_names()
    if "designs" not in tables:
        op.create_table(
            "designs",
            sa.Column("session_id", sa.String(), nullable=False),
            sa.Column("title", sa.String(), nullable=False, server_default=""),
            sa.Column("current_version", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("catalogue", sa.Text(), nullable=True),
            sa.Column("created_at", sa.String(), nullable=False),
            sa.Column("updated_at", sa.String(), nullable=False),
            sa.PrimaryKeyConstraint("session_id"),
        )
    if "design_versions" not in tables:
        op.create_table(
            "design_versions",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("session_id", sa.String(), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("title", sa.String(), nullable=False),
            sa.Column("html", sa.Text(), nullable=False),
            sa.Column("summary", sa.String(), nullable=False),
            sa.Column("reverted_from", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.String(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("session_id", "version", name="uq_design_session_version"),
        )


def downgrade() -> None:
    op.drop_table("design_versions")
    op.drop_table("designs")

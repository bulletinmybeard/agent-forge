"""Add chat_sessions.workdir and chat_sessions.workdir_host.

Revision ID: 010_session_workdir
Revises: 009_user_instructions
Create Date: 2026-12-09
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "010_session_workdir"
down_revision: Union[str, Sequence[str], None] = "009_user_instructions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "chat_sessions" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("chat_sessions")}
    if "workdir" not in columns:
        op.add_column("chat_sessions", sa.Column("workdir", sa.String(length=1024), nullable=True))
    if "workdir_host" not in columns:
        op.add_column("chat_sessions", sa.Column("workdir_host", sa.String(length=255), nullable=True))
    indexes = {index["name"] for index in inspector.get_indexes("chat_sessions")}
    if "ix_chat_sessions_workdir" not in indexes:
        op.create_index("ix_chat_sessions_workdir", "chat_sessions", ["workdir"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "chat_sessions" not in inspector.get_table_names():
        return
    indexes = {index["name"] for index in inspector.get_indexes("chat_sessions")}
    if "ix_chat_sessions_workdir" in indexes:
        op.drop_index("ix_chat_sessions_workdir", table_name="chat_sessions")
    columns = {column["name"] for column in inspector.get_columns("chat_sessions")}
    for name in ("workdir_host", "workdir"):
        if name in columns:
            op.drop_column("chat_sessions", name)

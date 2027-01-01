"""Add component drafts to design versions.

Revision ID: 013_design_components
Revises: 012_designs
Create Date: 2026-12-29
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "013_design_components"
down_revision: Union[str, Sequence[str], None] = "012_designs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("design_versions")}
    if "components" not in columns:
        op.add_column("design_versions", sa.Column("components", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("design_versions") as batch:
        batch.drop_column("components")

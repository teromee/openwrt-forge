"""Add enrollment_token column to sites for Builder Step 4 auto-fill.

Revision ID: 0002_site_enrollment_token
Revises: 0001_initial_schema
Create Date: 2026-12-12 16:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_site_enrollment_token"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("sites") as batch_op:
        batch_op.add_column(sa.Column("enrollment_token", sa.String(length=255), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("sites") as batch_op:
        batch_op.drop_column("enrollment_token")

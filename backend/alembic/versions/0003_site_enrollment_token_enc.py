"""Add enrollment_token_enc column to sites for encrypted Builder Step 4 auto-fill.

Revision ID: 0003_site_enrollment_token_enc
Revises: 0002_site_enrollment_token
Create Date: 2026-12-24 05:15:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_site_enrollment_token_enc"
down_revision = "0002_site_enrollment_token"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("sites") as batch_op:
        batch_op.add_column(sa.Column("enrollment_token_enc", sa.String(length=512), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("sites") as batch_op:
        batch_op.drop_column("enrollment_token_enc")

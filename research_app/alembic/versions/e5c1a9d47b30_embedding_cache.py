"""embedding_cache: embedded texts kept across runs (key = sha256 of model, dimensions, task type, text)

Revision ID: e5c1a9d47b30
Revises: a6d4e2b7c915
Create Date: 2026-11-30 18:00:00
"""
from typing import Sequence, Union

import pgvector.sqlalchemy
import sqlalchemy as sa
from alembic import op

revision: str = 'e5c1a9d47b30'
down_revision: Union[str, None] = 'a6d4e2b7c915'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'embedding_cache',
        sa.Column('key', sa.String(length=64), nullable=False),
        sa.Column('model', sa.String(length=100), nullable=False),
        sa.Column('dimensions', sa.Integer(), nullable=False),
        sa.Column('task_type', sa.String(length=40), nullable=False),
        sa.Column('embedding', pgvector.sqlalchemy.Vector(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('key'),
    )


def downgrade() -> None:
    op.drop_table('embedding_cache')

"""paper_analyses.summary: the topic-independent summary from the same reading call, reused by every topic

Revision ID: a6d4e2b7c915
Revises: 3f8a1c6d2b90
Create Date: 2026-11-30 15:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'a6d4e2b7c915'
down_revision: Union[str, None] = '3f8a1c6d2b90'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('paper_analyses', sa.Column('summary', postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.drop_column('paper_analyses', 'summary')

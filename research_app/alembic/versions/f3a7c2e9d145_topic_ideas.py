"""topic_syntheses.ideas: research ideas (new studies the papers point to, each with a how-to guide)

Revision ID: f3a7c2e9d145
Revises: e8b2c4d6f1a3
Create Date: 2026-12-04 12:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'f3a7c2e9d145'
down_revision: Union[str, None] = 'e8b2c4d6f1a3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('topic_syntheses', sa.Column('ideas', postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.drop_column('topic_syntheses', 'ideas')

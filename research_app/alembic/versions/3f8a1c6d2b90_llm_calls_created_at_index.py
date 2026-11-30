"""llm_calls.created_at index: the all-users daily token check (global budget) runs before every job

Revision ID: 3f8a1c6d2b90
Revises: dbbe6479d1b1
Create Date: 2026-11-30 12:00:00
"""
from typing import Sequence, Union

from alembic import op

revision: str = '3f8a1c6d2b90'
down_revision: Union[str, None] = 'dbbe6479d1b1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # CONCURRENTLY: llm_calls is written by every LLM call; don't block those writes while the index builds
    with op.get_context().autocommit_block():
        op.create_index('ix_llm_calls_created_at', 'llm_calls', ['created_at'], unique=False,
                        postgresql_concurrently=True, if_not_exists=True)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index('ix_llm_calls_created_at', table_name='llm_calls', postgresql_concurrently=True,
                      if_exists=True)

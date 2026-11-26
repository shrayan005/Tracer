"""paper owner for uploads

papers.owner_user_id: NULL = shared open-access paper, a user id = that user's private uploaded PDF.

Revision ID: 510bae6eb6d7
Revises: a1d3e5f7b9c2
Create Date: 2026-11-24 08:14:53.785048
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '510bae6eb6d7'
down_revision: Union[str, None] = 'a1d3e5f7b9c2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

FK_NAME = 'papers_owner_user_id_fkey'   # Postgres's default name, written out so downgrade can drop it


def upgrade() -> None:
    op.add_column('papers', sa.Column('owner_user_id', sa.Integer(), nullable=True))
    op.create_index(op.f('ix_papers_owner_user_id'), 'papers', ['owner_user_id'], unique=False)
    op.create_foreign_key(FK_NAME, 'papers', 'users', ['owner_user_id'], ['id'], ondelete='CASCADE')


def downgrade() -> None:
    op.drop_constraint(FK_NAME, 'papers', type_='foreignkey')
    op.drop_index(op.f('ix_papers_owner_user_id'), table_name='papers')
    op.drop_column('papers', 'owner_user_id')

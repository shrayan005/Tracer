"""user document paper

user_documents.paper_id: the uploader's OWN private paper for a file. One file can be uploaded by several
users, and each gets their own paper, so this lives on the user's link, not on documents.paper_id.

Revision ID: 8b3721cccf13
Revises: 510bae6eb6d7
Create Date: 2026-11-24
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '8b3721cccf13'
down_revision: Union[str, None] = '510bae6eb6d7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

FK_NAME = 'user_documents_paper_id_fkey'


def upgrade() -> None:
    op.add_column('user_documents', sa.Column('paper_id', sa.Integer(), nullable=True))
    op.create_index(op.f('ix_user_documents_paper_id'), 'user_documents', ['paper_id'], unique=False)
    op.create_foreign_key(FK_NAME, 'user_documents', 'papers', ['paper_id'], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    op.drop_constraint(FK_NAME, 'user_documents', type_='foreignkey')
    op.drop_index(op.f('ix_user_documents_paper_id'), table_name='user_documents')
    op.drop_column('user_documents', 'paper_id')

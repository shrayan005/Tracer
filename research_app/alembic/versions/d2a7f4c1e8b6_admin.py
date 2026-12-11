"""admin pages: users.is_admin + admin_actions (who changed what, from the admin pages or the CLI)

Revision ID: d2a7f4c1e8b6
Revises: b6d41e7a9c20
Create Date: 2026-12-11 12:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'd2a7f4c1e8b6'
down_revision: Union[str, None] = 'b6d41e7a9c20'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('users', sa.Column('is_admin', sa.Boolean(), server_default='false', nullable=False))
    op.create_table(
        'admin_actions',
        sa.Column('id', sa.BigInteger(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('admin_id', sa.Integer(), nullable=True),
        sa.Column('action', sa.String(length=40), nullable=False),
        sa.Column('target', sa.String(length=320), nullable=False),
        sa.Column('detail', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['admin_id'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_admin_actions_created_at', 'admin_actions', ['created_at'])


def downgrade() -> None:
    op.drop_index('ix_admin_actions_created_at', table_name='admin_actions')
    op.drop_table('admin_actions')
    op.drop_column('users', 'is_admin')

"""admin_accounts: admins are separate accounts with their own login; users.is_admin is dropped

Revision ID: e4b9c2d7a1f3
Revises: d2a7f4c1e8b6
Create Date: 2026-12-11 15:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'e4b9c2d7a1f3'
down_revision: Union[str, None] = 'd2a7f4c1e8b6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'admin_accounts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('email', sa.String(length=320), nullable=False),
        sa.Column('password_hash', sa.String(length=255), nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('last_login_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('email'),
    )
    # the log's admin_id pointed at users: those rows were made by user-admins, who no longer exist as admins
    op.drop_constraint('admin_actions_admin_id_fkey', 'admin_actions', type_='foreignkey')
    op.execute("UPDATE admin_actions SET admin_id = NULL, detail = coalesce(detail || ' · ', '') || 'by a former "
               "user-admin' WHERE admin_id IS NOT NULL")
    op.create_foreign_key('admin_actions_admin_id_fkey', 'admin_actions', 'admin_accounts', ['admin_id'], ['id'],
                          ondelete='SET NULL')
    op.drop_column('users', 'is_admin')


def downgrade() -> None:
    op.add_column('users', sa.Column('is_admin', sa.Boolean(), server_default='false', nullable=False))
    op.drop_constraint('admin_actions_admin_id_fkey', 'admin_actions', type_='foreignkey')
    op.execute("UPDATE admin_actions SET admin_id = NULL")
    op.create_foreign_key('admin_actions_admin_id_fkey', 'admin_actions', 'users', ['admin_id'], ['id'],
                          ondelete='SET NULL')
    op.drop_table('admin_accounts')

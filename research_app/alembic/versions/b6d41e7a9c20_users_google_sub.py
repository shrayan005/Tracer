"""users.google_sub: log in with Google (the Google account's id, linked to one user)

Revision ID: b6d41e7a9c20
Revises: f3a7c2e9d145
Create Date: 2026-12-09 12:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'b6d41e7a9c20'
down_revision: Union[str, None] = 'f3a7c2e9d145'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('users', sa.Column('google_sub', sa.String(length=255), nullable=True))
    op.create_unique_constraint('users_google_sub_key', 'users', ['google_sub'])


def downgrade() -> None:
    op.drop_constraint('users_google_sub_key', 'users', type_='unique')
    op.drop_column('users', 'google_sub')

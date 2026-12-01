"""job_spans: the timeline of every job (tracing with OpenTelemetry)

Revision ID: b7d2e9f4a1c3
Revises: e5c1a9d47b30
Create Date: 2026-12-01 10:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'b7d2e9f4a1c3'
down_revision: Union[str, None] = 'e5c1a9d47b30'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'job_spans',
        sa.Column('id', sa.BigInteger(), nullable=False),
        sa.Column('job_id', sa.Integer(), nullable=False),
        sa.Column('span_id', sa.String(length=16), nullable=False),
        sa.Column('parent_id', sa.String(length=16), nullable=True),
        sa.Column('name', sa.String(length=200), nullable=False),
        sa.Column('kind', sa.String(length=20), nullable=False),
        sa.Column('start_ms', sa.Integer(), nullable=False),
        sa.Column('duration_ms', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=10), nullable=False),
        sa.Column('attrs', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(['job_id'], ['jobs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_job_spans_job_id'), 'job_spans', ['job_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_job_spans_job_id'), table_name='job_spans')
    op.drop_table('job_spans')

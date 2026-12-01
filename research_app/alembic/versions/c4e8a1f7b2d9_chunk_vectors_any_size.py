"""paper_chunks.embedding: vectors of any size (local embedding models), without the unused HNSW index

A local model (bge-small: 384 dimensions) and Gemini (768) can't share a vector(768) column. Searches always filter
by a topic's papers first: EXPLAIN (1 Dec 2026) shows Postgres reads them through ix_paper_chunks_paper_id and sorts
~300 rows exactly (10 ms); the HNSW index was not used. An HNSW index needs a fixed size, so it goes. Every row
keeps its vector; index_version says which model made it.

Revision ID: c4e8a1f7b2d9
Revises: b7d2e9f4a1c3
Create Date: 2026-12-01 14:00:00
"""
from typing import Sequence, Union

from alembic import op

revision: str = 'c4e8a1f7b2d9'
down_revision: Union[str, None] = 'b7d2e9f4a1c3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index('ix_paper_chunks_embedding', table_name='paper_chunks')
    op.execute("ALTER TABLE paper_chunks ALTER COLUMN embedding TYPE vector")


def downgrade() -> None:
    # only works while every stored vector has 768 dimensions (re-index with Gemini first)
    op.execute("ALTER TABLE paper_chunks ALTER COLUMN embedding TYPE vector(768)")
    op.create_index('ix_paper_chunks_embedding', 'paper_chunks', ['embedding'], unique=False,
                    postgresql_using='hnsw', postgresql_with={'m': 16, 'ef_construction': 64},
                    postgresql_ops={'embedding': 'vector_cosine_ops'})

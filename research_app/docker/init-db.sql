-- runs once, when the Postgres container creates its empty database: the migrations expect pgvector to exist
CREATE EXTENSION IF NOT EXISTS vector;

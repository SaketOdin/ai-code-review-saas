"""Optional pgvector table for similar-past-findings retrieval.

Runs only on PostgreSQL, and only when the ``vector`` extension is available on the
server (e.g. the ``pgvector/pgvector`` image). On SQLite, or on a Postgres without
pgvector, it is a no-op and the app uses the in-memory vector index.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DIM = 256  # must match app.adapters.vectors.DIM


def _pgvector_available() -> bool:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return False
    found = bind.execute(sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")).first()
    return found is not None


def upgrade() -> None:
    if not _pgvector_available():
        return
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS finding_vectors (
            id VARCHAR(32) PRIMARY KEY,
            org_id VARCHAR(32) NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
            review_id VARCHAR(32) NOT NULL,
            title VARCHAR(300) NOT NULL,
            file VARCHAR(500) NOT NULL,
            severity VARCHAR(16) NOT NULL,
            embedding vector({DIM}) NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_finding_vectors_org ON finding_vectors (org_id)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_finding_vectors_hnsw ON finding_vectors "
        "USING hnsw (embedding vector_cosine_ops)"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TABLE IF EXISTS finding_vectors")

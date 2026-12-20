"""Alembic migrations match the ORM models; production settings refuse insecure defaults."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.engine import Connection

from app.config import Settings
from app.db.models import Base

API_DIR = Path(__file__).resolve().parents[1]


def test_alembic_upgrade_head_matches_models(tmp_path: Path) -> None:
    db = tmp_path / "migrated.db"
    env = {**os.environ, "CRS_DATABASE_URL": f"sqlite+aiosqlite:///{db.as_posix()}"}
    proc = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=API_DIR, env=env,
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr

    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    engine = create_engine(f"sqlite:///{db.as_posix()}")
    with engine.connect() as conn:
        diffs = _compare(conn, compare_metadata, MigrationContext)
    engine.dispose()
    assert diffs == [], f"models and migrations differ: {diffs}"


def _compare(conn: Connection, compare_metadata: object, migration_context: object) -> list[object]:
    ctx = migration_context.configure(conn)  # type: ignore[attr-defined]
    return list(compare_metadata(ctx, Base.metadata))  # type: ignore[operator]


def test_prod_settings_reject_insecure_defaults() -> None:
    with pytest.raises(ValidationError):
        Settings(env="prod")
    with pytest.raises(ValidationError):
        Settings(env="prod", jwt_secret="x" * 40, cookie_secure=False)
    ok = Settings(env="prod", jwt_secret="x" * 40, cookie_secure=True)
    assert ok.env == "prod"

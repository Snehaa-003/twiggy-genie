"""Shared fixtures for Phase 1 database, migration, and seeding tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import build_engine

BACKEND_DIR = Path(__file__).resolve().parent.parent
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"
DATASET_DIR = BACKEND_DIR.parent / "dataset"


def make_alembic_config(database_url: str) -> Config:
    """Create an Alembic Config pointing at an isolated test database URL."""
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


@pytest.fixture()
def test_db_url(tmp_path: Path) -> str:
    """Return an isolated temporary SQLite database URL."""
    db_file = tmp_path / "phase1_test.db"
    return f"sqlite:///{db_file.as_posix()}"


@pytest.fixture()
def migrated_engine(test_db_url: str) -> Engine:
    """Run Alembic upgrade head against a fresh database and yield its engine."""
    cfg = make_alembic_config(test_db_url)
    command.upgrade(cfg, "head")
    engine = build_engine(test_db_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def db_session(migrated_engine: Engine) -> Session:
    """Yield a fresh SQLAlchemy session connected to the migrated database."""
    factory = sessionmaker(bind=migrated_engine, autoflush=False, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def dataset_dir() -> Path:
    """Return path to the unmodified root dataset/ directory."""
    return DATASET_DIR

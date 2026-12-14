"""Concurrency-safe startup Alembic migration runner for PostgreSQL deployments."""

import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.core.config import BASE_DIR
from app.db.session import engine

logger = logging.getLogger("roomiesplit.migrations")

_MIGRATION_LOCK_KEY = 8421007


def run_startup_migrations() -> None:
    """Apply pending forward-only Alembic migrations on PostgreSQL under a transaction lock."""
    if engine.dialect.name != "postgresql":
        return

    alembic_ini = Path(BASE_DIR) / "alembic.ini"
    migrations_dir = Path(BASE_DIR) / "app" / "db" / "migrations"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("script_location", str(migrations_dir))

    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _MIGRATION_LOCK_KEY})
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
    logger.info("PostgreSQL Alembic migrations are up to date (head).")

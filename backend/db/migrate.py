"""Apply the schema. Idempotent (every statement is IF NOT EXISTS)."""
from __future__ import annotations

from pathlib import Path

from .adapter import DB, db as default_db

SCHEMA = Path(__file__).with_name("schema.sql")
VERSION = "2026-11-001-initial"


def apply_schema(database: DB | None = None) -> str:
    database = database or default_db
    database.script(SCHEMA.read_text())
    database.execute(
        "INSERT INTO schema_migrations (version) VALUES (:v) ON CONFLICT (version) DO NOTHING", {"v": VERSION}
    )
    return VERSION

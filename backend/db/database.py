"""SQLite database connection, initialization, and transaction management."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from backend.config import DATABASE_URL

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def resolve_sqlite_path(db_url: str | None = None) -> Path:
    """Resolve a sqlite:/// URL or filesystem path to an absolute Path."""
    url = db_url or DATABASE_URL
    if url.startswith("sqlite:///"):
        raw_path = url[len("sqlite:///"):]
    elif url.startswith("sqlite://"):
        raw_path = url[len("sqlite://"):]
    else:
        raise ValueError(
            f"Unsupported DATABASE_URL scheme for SQLite adapter: {url}. "
            "Configure a Postgres adapter for Phase 2."
        )
    path = Path(raw_path)
    if not path.is_absolute():
        path = Path(__file__).resolve().parent.parent.parent / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """Open a configured SQLite connection with foreign keys and Row factory."""
    resolved = db_path or resolve_sqlite_path()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(resolved), timeout=15.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


@contextmanager
def transaction(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Context manager wrapping an IMMEDIATE SQLite write transaction."""
    conn = get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE;")
        yield conn
        conn.execute("COMMIT;")
    except Exception:
        conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()


def init_schema(db_path: Path | None = None) -> None:
    """Create tables from schema.sql if they do not exist."""
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    conn = get_connection(db_path)
    try:
        conn.executescript(schema_sql)
    finally:
        conn.close()


def ensure_seeded(db_path: Path | None = None) -> None:
    """Initialize schema and auto-seed if the database has no accounts yet."""
    from backend.db.seed import seed_database

    init_schema(db_path)
    conn = get_connection(db_path)
    try:
        count = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
    finally:
        conn.close()

    if count == 0:
        seed_database(db_path)


def reset_database(db_path: Path | None = None) -> None:
    """Drop all data and cleanly re-seed the database for reproducible demos/evals."""
    from backend.db.seed import seed_database

    resolved = db_path or resolve_sqlite_path()
    if resolved.exists():
        # Clear tables in FK-safe order so open connections don't hold stale file handles
        init_schema(resolved)
        with transaction(resolved) as conn:
            for table in (
                "ticket_metrics",
                "audit_logs",
                "pending_approvals",
                "escalations",
                "refunds",
                "shipments",
                "orders",
                "accounts",
                "conversations",
            ):
                conn.execute(f"DELETE FROM {table};")
    else:
        init_schema(resolved)
    seed_database(resolved)

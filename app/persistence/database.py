"""Small SQLite database used only for local history and preferences."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.persistence.migrations import apply_migrations


SCHEMA = """
CREATE TABLE IF NOT EXISTS operations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_type TEXT NOT NULL,
    date_from TEXT NOT NULL,
    date_to TEXT NOT NULL,
    formats TEXT NOT NULL,
    destination TEXT NOT NULL,
    status TEXT NOT NULL,
    total_found INTEGER NOT NULL DEFAULT 0,
    total_downloaded INTEGER NOT NULL DEFAULT 0,
    total_existing INTEGER NOT NULL DEFAULT 0,
    total_failed INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS operation_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id INTEGER NOT NULL REFERENCES operations(id) ON DELETE CASCADE,
    portal_id TEXT,
    note_number TEXT,
    issue_date TEXT,
    issuer_cnpj TEXT,
    issuer_name TEXT,
    situation TEXT,
    xml_status TEXT NOT NULL DEFAULT 'pending',
    pdf_status TEXT NOT NULL DEFAULT 'pending',
    xml_path TEXT,
    pdf_path TEXT,
    error_message TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class ClosingConnection(sqlite3.Connection):
    """Commit/rollback like sqlite3.Connection and also release Windows handles."""

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


class LocalDatabase:
    def __init__(self, path: Path):
        self.path = path

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(
            self.path,
            timeout=30,
            factory=ClosingConnection,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    def initialize(self) -> None:
        with self.connect() as connection:
            connection.executescript(SCHEMA)
            apply_migrations(connection)

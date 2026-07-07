"""
SQLite database setup and lightweight schema maintenance.
"""

import sqlite3

from sqlalchemy import event
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import declarative_base, sessionmaker

from app.config import settings


DATABASE_URL = settings.get_database_url()

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False},
    echo=settings.debug,
)


@event.listens_for(engine, "connect")
def _configure_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    """Apply pragmatic SQLite settings for safer concurrent local access."""
    if not isinstance(dbapi_connection, sqlite3.Connection):
        return
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA busy_timeout = 30000")
    cursor.execute("PRAGMA journal_mode = WAL")
    cursor.execute("PRAGMA synchronous = NORMAL")
    cursor.close()

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    """Yield a database session for FastAPI dependencies."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _ensure_document_columns() -> None:
    """Add new document columns on existing SQLite databases when needed."""
    inspector = inspect(engine)
    if "documents" not in inspector.get_table_names():
        return

    existing_columns = {column["name"] for column in inspector.get_columns("documents")}
    missing_columns = {
        "document_family": "ALTER TABLE documents ADD COLUMN document_family VARCHAR(10) DEFAULT 'NFE' NOT NULL",
        "file_format": "ALTER TABLE documents ADD COLUMN file_format VARCHAR(10) DEFAULT 'XML' NOT NULL",
        "issuer_name": "ALTER TABLE documents ADD COLUMN issuer_name VARCHAR(120)",
        "recipient_name": "ALTER TABLE documents ADD COLUMN recipient_name VARCHAR(120)",
    }

    with engine.begin() as connection:
        for column_name, statement in missing_columns.items():
            if column_name not in existing_columns:
                connection.execute(text(statement))

        # Normalize legacy rows to the new mock defaults.
        connection.execute(
            text(
                """
                UPDATE documents
                SET document_family = COALESCE(NULLIF(document_family, ''), 'NFE'),
                    file_format = COALESCE(NULLIF(file_format, ''), 'XML'),
                    status = CASE
                        WHEN status IN ('processado', 'pendente', '') THEN 'autorizada'
                        ELSE status
                    END
                """
            )
        )


def _ensure_sync_log_columns() -> None:
    """Add new sync log columns on existing SQLite databases when needed."""
    inspector = inspect(engine)
    if "sync_logs" not in inspector.get_table_names():
        return

    existing_columns = {column["name"] for column in inspector.get_columns("sync_logs")}
    missing_columns = {
        "mode": "ALTER TABLE sync_logs ADD COLUMN mode VARCHAR(10) DEFAULT 'MOCK' NOT NULL",
        "company_cnpj": "ALTER TABLE sync_logs ADD COLUMN company_cnpj VARCHAR(14)",
        "sefaz_env": "ALTER TABLE sync_logs ADD COLUMN sefaz_env VARCHAR(20)",
        "sync_state": "ALTER TABLE sync_logs ADD COLUMN sync_state VARCHAR(50)",
        "requested_nsu": "ALTER TABLE sync_logs ADD COLUMN requested_nsu VARCHAR(15)",
        "response_ult_nsu": "ALTER TABLE sync_logs ADD COLUMN response_ult_nsu VARCHAR(15)",
        "response_max_nsu": "ALTER TABLE sync_logs ADD COLUMN response_max_nsu VARCHAR(15)",
        "documents_seen": "ALTER TABLE sync_logs ADD COLUMN documents_seen INTEGER DEFAULT 0 NOT NULL",
        "endpoint": "ALTER TABLE sync_logs ADD COLUMN endpoint TEXT",
        "filters_json": "ALTER TABLE sync_logs ADD COLUMN filters_json TEXT",
        "state_before": "ALTER TABLE sync_logs ADD COLUMN state_before TEXT",
        "state_after": "ALTER TABLE sync_logs ADD COLUMN state_after TEXT",
    }

    with engine.begin() as connection:
        for column_name, statement in missing_columns.items():
            if column_name not in existing_columns:
                connection.execute(text(statement))

        connection.execute(
            text(
                """
                UPDATE sync_logs
                SET mode = COALESCE(NULLIF(mode, ''), 'MOCK'),
                    sefaz_env = COALESCE(NULLIF(sefaz_env, ''), 'homologacao')
                """
            )
        )


def _ensure_app_state_columns() -> None:
    """Add NSU state-tracking columns on existing SQLite databases when needed."""
    inspector = inspect(engine)
    if "app_state" not in inspector.get_table_names():
        return

    existing_columns = {column["name"] for column in inspector.get_columns("app_state")}
    missing_columns = {
        "company_cnpj": "ALTER TABLE app_state ADD COLUMN company_cnpj VARCHAR(14)",
        "mode": "ALTER TABLE app_state ADD COLUMN mode VARCHAR(10) DEFAULT 'MOCK' NOT NULL",
        "sefaz_env": "ALTER TABLE app_state ADD COLUMN sefaz_env VARCHAR(20)",
        "last_nsu_consumed": "ALTER TABLE app_state ADD COLUMN last_nsu_consumed VARCHAR(15) DEFAULT '0' NOT NULL",
        "last_max_nsu_seen": "ALTER TABLE app_state ADD COLUMN last_max_nsu_seen VARCHAR(15) DEFAULT '0' NOT NULL",
        "sefaz_blocked_until": "ALTER TABLE app_state ADD COLUMN sefaz_blocked_until DATETIME",
        "local_blocked_until": "ALTER TABLE app_state ADD COLUMN local_blocked_until DATETIME",
        "nsu_no_docs_blocked_until": "ALTER TABLE app_state ADD COLUMN nsu_no_docs_blocked_until DATETIME",
        "sefaz_consumo_indevido_blocked_until": "ALTER TABLE app_state ADD COLUMN sefaz_consumo_indevido_blocked_until DATETIME",
        "state_updated_at": "ALTER TABLE app_state ADD COLUMN state_updated_at DATETIME",
        "last_error_code": "ALTER TABLE app_state ADD COLUMN last_error_code VARCHAR(50)",
        "last_error_message": "ALTER TABLE app_state ADD COLUMN last_error_message TEXT",
        "last_sync_state": "ALTER TABLE app_state ADD COLUMN last_sync_state VARCHAR(50)",
        "nsu_inconsistent": "ALTER TABLE app_state ADD COLUMN nsu_inconsistent BOOLEAN DEFAULT 0 NOT NULL",
    }

    with engine.begin() as connection:
        for column_name, statement in missing_columns.items():
            if column_name not in existing_columns:
                connection.execute(text(statement))

        connection.execute(
            text(
                """
                UPDATE app_state
                SET mode = COALESCE(NULLIF(mode, ''), 'MOCK'),
                    sefaz_env = COALESCE(NULLIF(sefaz_env, ''), 'homologacao'),
                    last_nsu_consumed = COALESCE(NULLIF(last_nsu_consumed, ''), COALESCE(NULLIF(last_nsu, ''), '0')),
                    last_max_nsu_seen = COALESCE(NULLIF(last_max_nsu_seen, ''), COALESCE(NULLIF(last_max_nsu, ''), '0')),
                    nsu_no_docs_blocked_until = COALESCE(nsu_no_docs_blocked_until, local_blocked_until),
                    sefaz_consumo_indevido_blocked_until = COALESCE(sefaz_consumo_indevido_blocked_until, sefaz_blocked_until),
                    state_updated_at = COALESCE(state_updated_at, updated_at, created_at),
                    last_error_message = COALESCE(last_error_message, last_message)
                """
            )
        )


def init_db() -> None:
    """Create tables and apply lightweight compatibility fixes."""
    import app.models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    _ensure_document_columns()
    _ensure_app_state_columns()
    _ensure_sync_log_columns()

"""Small transactional SQLite migrations; existing user data is never deleted."""

from __future__ import annotations

import sqlite3


MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        1,
        """
        CREATE TABLE IF NOT EXISTS adn_cursor (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_cnpj TEXT NOT NULL,
            environment TEXT NOT NULL,
            last_committed_nsu INTEGER NOT NULL DEFAULT 0 CHECK(last_committed_nsu >= 0),
            blocked_until TEXT,
            last_http_status INTEGER,
            last_error_code TEXT,
            last_success_at TEXT,
            lease_id TEXT,
            lease_until TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(company_cnpj, environment)
        );

        CREATE TABLE IF NOT EXISTS adn_inbox_batch (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_cnpj TEXT NOT NULL,
            environment TEXT NOT NULL,
            requested_nsu INTEGER NOT NULL CHECK(requested_nsu >= 0),
            first_nsu INTEGER,
            last_nsu INTEGER,
            next_nsu INTEGER NOT NULL,
            payload_sha256 TEXT NOT NULL,
            raw_payload_path TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('received','processing','processed','failed')),
            attempts INTEGER NOT NULL DEFAULT 0,
            error_code TEXT,
            error_message TEXT,
            received_at TEXT NOT NULL,
            processing_started_at TEXT,
            processed_at TEXT,
            UNIQUE(company_cnpj, environment, payload_sha256)
        );

        CREATE TABLE IF NOT EXISTS adn_inbox_item (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL REFERENCES adn_inbox_batch(id) ON DELETE CASCADE,
            nsu INTEGER,
            document_type TEXT NOT NULL,
            access_key TEXT,
            payload_sha256 TEXT,
            payload_path TEXT,
            status TEXT NOT NULL,
            error_code TEXT,
            error_message TEXT,
            processed_at TEXT,
            UNIQUE(batch_id, nsu, document_type)
        );

        CREATE TABLE IF NOT EXISTS nfse_document (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_cnpj TEXT NOT NULL,
            environment TEXT NOT NULL,
            nsu INTEGER,
            document_type TEXT NOT NULL DEFAULT 'NFSE',
            official_identifier TEXT,
            access_key TEXT,
            document_number TEXT,
            series TEXT,
            issue_date TEXT,
            generated_at TEXT,
            competence TEXT,
            direction TEXT NOT NULL DEFAULT 'indefinida',
            classification_reason TEXT,
            issuer_cnpj TEXT,
            issuer_name TEXT,
            recipient_cnpj TEXT,
            recipient_name TEXT,
            intermediary_cnpj TEXT,
            intermediary_name TEXT,
            service_value TEXT,
            situation TEXT,
            is_cancelled INTEGER NOT NULL DEFAULT 0,
            municipality TEXT,
            xml_cache_path TEXT,
            official_pdf_cache_path TEXT,
            xml_sha256 TEXT,
            pdf_sha256 TEXT,
            layout_version TEXT,
            ibs_cbs_present INTEGER NOT NULL DEFAULT 0,
            processing_status TEXT NOT NULL DEFAULT 'processed',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE UNIQUE INDEX IF NOT EXISTS uq_nfse_access_key
            ON nfse_document(company_cnpj, environment, access_key)
            WHERE access_key IS NOT NULL AND access_key <> '';
        CREATE UNIQUE INDEX IF NOT EXISTS uq_nfse_xml_hash
            ON nfse_document(company_cnpj, environment, xml_sha256)
            WHERE xml_sha256 IS NOT NULL AND xml_sha256 <> '';
        CREATE UNIQUE INDEX IF NOT EXISTS uq_nfse_nsu_type
            ON nfse_document(company_cnpj, environment, nsu, document_type)
            WHERE nsu IS NOT NULL;
        CREATE INDEX IF NOT EXISTS ix_nfse_issue_date ON nfse_document(issue_date);
        CREATE INDEX IF NOT EXISTS ix_nfse_direction ON nfse_document(direction);
        CREATE INDEX IF NOT EXISTS ix_nfse_issuer_cnpj ON nfse_document(issuer_cnpj);
        CREATE INDEX IF NOT EXISTS ix_nfse_recipient_cnpj ON nfse_document(recipient_cnpj);
        CREATE INDEX IF NOT EXISTS ix_nfse_access_key ON nfse_document(access_key);
        CREATE INDEX IF NOT EXISTS ix_nfse_nsu ON nfse_document(nsu);

        CREATE TABLE IF NOT EXISTS catalog_coverage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_cnpj TEXT NOT NULL,
            environment TEXT NOT NULL,
            first_contiguous_nsu INTEGER,
            last_contiguous_nsu INTEGER,
            earliest_document_date TEXT,
            latest_document_date TEXT,
            last_sync_at TEXT,
            initial_load_completed INTEGER NOT NULL DEFAULT 0,
            continuous INTEGER NOT NULL DEFAULT 0,
            warnings TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(company_cnpj, environment)
        );

        CREATE TABLE IF NOT EXISTS export_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id INTEGER NOT NULL REFERENCES nfse_document(id) ON DELETE CASCADE,
            format TEXT NOT NULL,
            destination_path TEXT NOT NULL,
            content_sha256 TEXT NOT NULL,
            status TEXT NOT NULL,
            exported_at TEXT NOT NULL,
            UNIQUE(document_id, format, destination_path, content_sha256)
        );
        """,
    ),
)


def apply_migrations(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    applied = {
        int(row[0])
        for row in connection.execute("SELECT version FROM schema_migrations").fetchall()
    }
    for version, script in MIGRATIONS:
        if version in applied:
            continue
        connection.executescript(script)
        connection.execute("INSERT INTO schema_migrations(version) VALUES (?)", (version,))

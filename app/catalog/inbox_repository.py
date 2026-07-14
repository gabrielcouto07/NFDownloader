"""Durable raw response storage committed before cursor advancement."""

from __future__ import annotations

import gzip
import hashlib
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.adn.models import AdnBatchResponse
from app.catalog.models import InboxBatchRecord
from app.persistence.database import LocalDatabase


class InboxRepository:
    def __init__(self, database: LocalDatabase, catalog_root: Path):
        self.database = database
        self.catalog_root = catalog_root

    def save_received(
        self,
        company_cnpj: str,
        environment: str,
        response: AdnBatchResponse,
    ) -> InboxBatchRecord:
        digest = hashlib.sha256(response.raw_payload).hexdigest()
        directory = self.catalog_root / company_cnpj / environment / "inbox"
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / f"{digest}.json.gz"
        if not destination.exists():
            temporary = directory / f".tmp-{uuid.uuid4().hex[:8]}.part"
            try:
                with temporary.open("xb") as raw_handle:
                    with gzip.GzipFile(fileobj=raw_handle, mode="wb", mtime=0) as compressed:
                        compressed.write(response.raw_payload)
                    raw_handle.flush()
                    os.fsync(raw_handle.fileno())
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)

        now = datetime.now(timezone.utc).isoformat()
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO adn_inbox_batch(
                    company_cnpj, environment, requested_nsu, first_nsu, last_nsu,
                    next_nsu, payload_sha256, raw_payload_path, status, received_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'received', ?)
                ON CONFLICT(company_cnpj, environment, payload_sha256) DO NOTHING
                """,
                (
                    company_cnpj,
                    environment,
                    response.requested_nsu,
                    response.first_nsu,
                    response.last_nsu,
                    response.next_nsu,
                    digest,
                    str(destination),
                    now,
                ),
            )
            row = connection.execute(
                """
                SELECT * FROM adn_inbox_batch
                WHERE company_cnpj=? AND environment=? AND payload_sha256=?
                """,
                (company_cnpj, environment, digest),
            ).fetchone()
        assert row is not None
        return self._from_row(row)

    def pending(self, company_cnpj: str, environment: str) -> tuple[InboxBatchRecord, ...]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM adn_inbox_batch
                WHERE company_cnpj=? AND environment=? AND status IN ('received','processing','failed')
                ORDER BY id
                """,
                (company_cnpj, environment),
            ).fetchall()
        return tuple(self._from_row(row) for row in rows)

    @staticmethod
    def load_payload(batch: InboxBatchRecord) -> bytes:
        with gzip.open(batch.raw_payload_path, "rb") as handle:
            return handle.read()

    def mark_processing(self, batch_id: int) -> None:
        with self.database.connect() as connection:
            connection.execute(
                """
                UPDATE adn_inbox_batch SET status='processing', attempts=attempts+1,
                    processing_started_at=?, error_code=NULL, error_message=NULL
                WHERE id=?
                """,
                (datetime.now(timezone.utc).isoformat(), batch_id),
            )

    def mark_processed(self, batch_id: int) -> None:
        with self.database.connect() as connection:
            connection.execute(
                "UPDATE adn_inbox_batch SET status='processed', processed_at=? WHERE id=?",
                (datetime.now(timezone.utc).isoformat(), batch_id),
            )

    def mark_failed(self, batch_id: int, code: str, message: str) -> None:
        with self.database.connect() as connection:
            connection.execute(
                """
                UPDATE adn_inbox_batch SET status='failed', error_code=?, error_message=?
                WHERE id=?
                """,
                (code[:80], message[:500], batch_id),
            )

    def record_item(
        self,
        batch_id: int,
        *,
        nsu: int | None,
        document_type: str,
        access_key: str | None,
        payload_sha256: str | None,
        payload_path: str | None,
        status: str,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO adn_inbox_item(
                    batch_id, nsu, document_type, access_key, payload_sha256,
                    payload_path, status, error_code, error_message, processed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(batch_id, nsu, document_type) DO UPDATE SET
                    access_key=excluded.access_key, payload_sha256=excluded.payload_sha256,
                    payload_path=excluded.payload_path, status=excluded.status,
                    error_code=excluded.error_code, error_message=excluded.error_message,
                    processed_at=excluded.processed_at
                """,
                (
                    batch_id,
                    nsu,
                    document_type,
                    access_key,
                    payload_sha256,
                    payload_path,
                    status,
                    error_code,
                    error_message[:500] if error_message else None,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    @staticmethod
    def _from_row(row) -> InboxBatchRecord:
        return InboxBatchRecord(
            id=int(row["id"]),
            requested_nsu=int(row["requested_nsu"]),
            first_nsu=int(row["first_nsu"]) if row["first_nsu"] is not None else None,
            last_nsu=int(row["last_nsu"]) if row["last_nsu"] is not None else None,
            next_nsu=int(row["next_nsu"]),
            raw_payload_path=str(row["raw_payload_path"]),
            status=str(row["status"]),
            attempts=int(row["attempts"]),
        )

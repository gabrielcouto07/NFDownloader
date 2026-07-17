"""Single monotonic cursor and local lease per company/environment."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from app.catalog.models import CursorRecord
from app.persistence.database import LocalDatabase


class SyncAlreadyRunning(RuntimeError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class CursorRepository:
    def __init__(self, database: LocalDatabase):
        self.database = database

    def get_or_create(self, company_cnpj: str, environment: str) -> CursorRecord:
        now = _now().isoformat()
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO adn_cursor(company_cnpj, environment, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(company_cnpj, environment) DO NOTHING
                """,
                (company_cnpj, environment, now, now),
            )
            row = connection.execute(
                "SELECT * FROM adn_cursor WHERE company_cnpj=? AND environment=?",
                (company_cnpj, environment),
            ).fetchone()
        assert row is not None
        return self._from_row(row)

    def acquire(self, company_cnpj: str, environment: str, *, lease_seconds: int = 300) -> str:
        lease_id = uuid.uuid4().hex
        now = _now()
        until = now + timedelta(seconds=max(30, lease_seconds))
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._ensure_row(connection, company_cnpj, environment, now.isoformat())
            row = connection.execute(
                "SELECT lease_id, lease_until FROM adn_cursor WHERE company_cnpj=? AND environment=?",
                (company_cnpj, environment),
            ).fetchone()
            active_until = _parse_datetime(row["lease_until"]) if row else None
            if row and row["lease_id"] and active_until and active_until > now:
                raise SyncAlreadyRunning("Já existe uma atualização em andamento para esta empresa.")
            connection.execute(
                """
                UPDATE adn_cursor SET lease_id=?, lease_until=?, updated_at=?
                WHERE company_cnpj=? AND environment=?
                """,
                (lease_id, until.isoformat(), now.isoformat(), company_cnpj, environment),
            )
        return lease_id

    def renew(self, company_cnpj: str, environment: str, lease_id: str, *, seconds: int = 300) -> None:
        now = _now()
        with self.database.connect() as connection:
            updated = connection.execute(
                """
                UPDATE adn_cursor SET lease_until=?, updated_at=?
                WHERE company_cnpj=? AND environment=? AND lease_id=?
                """,
                (
                    (now + timedelta(seconds=seconds)).isoformat(),
                    now.isoformat(),
                    company_cnpj,
                    environment,
                    lease_id,
                ),
            ).rowcount
        if not updated:
            raise SyncAlreadyRunning("A reserva da atualização não é mais válida.")

    def release(self, company_cnpj: str, environment: str, lease_id: str) -> None:
        with self.database.connect() as connection:
            connection.execute(
                """
                UPDATE adn_cursor SET lease_id=NULL, lease_until=NULL, updated_at=?
                WHERE company_cnpj=? AND environment=? AND lease_id=?
                """,
                (_now().isoformat(), company_cnpj, environment, lease_id),
            )

    def advance(
        self,
        company_cnpj: str,
        environment: str,
        new_last_nsu: int,
        *,
        http_status: int,
    ) -> None:
        if new_last_nsu < 0:
            raise ValueError("O cursor não pode ser negativo.")
        now = _now().isoformat()
        with self.database.connect() as connection:
            self._ensure_row(connection, company_cnpj, environment, now)
            current = connection.execute(
                "SELECT last_committed_nsu FROM adn_cursor WHERE company_cnpj=? AND environment=?",
                (company_cnpj, environment),
            ).fetchone()
            if current and new_last_nsu < int(current[0]):
                raise ValueError("O cursor ADN nunca pode diminuir.")
            connection.execute(
                """
                UPDATE adn_cursor
                SET last_committed_nsu=?, last_http_status=?, last_error_code=NULL,
                    last_success_at=?, updated_at=?
                WHERE company_cnpj=? AND environment=?
                """,
                (new_last_nsu, http_status, now, now, company_cnpj, environment),
            )

    def record_empty_success(self, company_cnpj: str, environment: str, http_status: int) -> None:
        now = _now().isoformat()
        with self.database.connect() as connection:
            connection.execute(
                """
                UPDATE adn_cursor SET last_http_status=?, last_error_code=NULL,
                    last_success_at=?, updated_at=?
                WHERE company_cnpj=? AND environment=?
                """,
                (http_status, now, now, company_cnpj, environment),
            )

    def block_until(
        self,
        company_cnpj: str,
        environment: str,
        blocked_until: datetime,
        *,
        http_status: int = 429,
        error_code: str = "RATE_LIMIT",
    ) -> None:
        with self.database.connect() as connection:
            connection.execute(
                """
                UPDATE adn_cursor SET blocked_until=?, last_http_status=?, last_error_code=?, updated_at=?
                WHERE company_cnpj=? AND environment=?
                """,
                (
                    blocked_until.isoformat(),
                    http_status,
                    error_code,
                    _now().isoformat(),
                    company_cnpj,
                    environment,
                ),
            )

    def next_requested_nsu(self, company_cnpj: str, environment: str) -> int:
        cursor = self.get_or_create(company_cnpj, environment)
        with self.database.connect() as connection:
            has_committed = connection.execute(
                """
                SELECT 1 FROM adn_inbox_batch
                WHERE company_cnpj=? AND environment=? AND last_nsu IS NOT NULL
                LIMIT 1
                """,
                (company_cnpj, environment),
            ).fetchone()
        return cursor.last_committed_nsu + 1 if has_committed else 0

    @staticmethod
    def _ensure_row(connection, company_cnpj: str, environment: str, now: str) -> None:
        connection.execute(
            """
            INSERT INTO adn_cursor(company_cnpj, environment, created_at, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(company_cnpj, environment) DO NOTHING
            """,
            (company_cnpj, environment, now, now),
        )

    @staticmethod
    def _from_row(row) -> CursorRecord:
        return CursorRecord(
            id=int(row["id"]),
            company_cnpj=str(row["company_cnpj"]),
            environment=str(row["environment"]),
            last_committed_nsu=int(row["last_committed_nsu"]),
            blocked_until=_parse_datetime(row["blocked_until"]),
            last_http_status=int(row["last_http_status"]) if row["last_http_status"] is not None else None,
            last_error_code=str(row["last_error_code"]) if row["last_error_code"] else None,
            last_success_at=_parse_datetime(row["last_success_at"]),
        )

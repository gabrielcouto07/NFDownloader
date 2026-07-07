"""Shared network lock used to serialize official NFS-e queries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import getpass
import json
from pathlib import Path
import socket
import uuid

from app.config import settings
from app.utils import db_now, logger


@dataclass
class LockRecord:
    """Represent the current lock owner on the shared network folder."""

    token: str
    user: str
    machine: str
    started_at: datetime
    expires_at: datetime
    query_type: str
    date_from: date
    date_to: date

    def to_payload(self) -> dict[str, str]:
        return {
            "token": self.token,
            "user": self.user,
            "machine": self.machine,
            "started_at": self.started_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "tipo": self.query_type,
            "periodo_inicio": self.date_from.isoformat(),
            "periodo_fim": self.date_to.isoformat(),
        }

    @classmethod
    def from_payload(cls, payload: dict[str, str]) -> "LockRecord":
        return cls(
            token=str(payload["token"]),
            user=str(payload["user"]),
            machine=str(payload["machine"]),
            started_at=datetime.fromisoformat(str(payload["started_at"])),
            expires_at=datetime.fromisoformat(str(payload["expires_at"])),
            query_type=str(payload.get("tipo") or payload.get("query_type")),
            date_from=date.fromisoformat(str(payload.get("periodo_inicio") or payload.get("date_from"))),
            date_to=date.fromisoformat(str(payload.get("periodo_fim") or payload.get("date_to"))),
        )


class LockService:
    """Acquire and release the single shared downloader execution lock."""

    def __init__(self, lock_file: Path | None = None) -> None:
        self.lock_file = lock_file or settings.get_nfse_lock_file_path()
        self.lock_file.parent.mkdir(parents=True, exist_ok=True)

    def acquire(self, *, query_type: str, date_from: date, date_to: date) -> tuple[bool, LockRecord]:
        """Try to create the shared lock file atomically."""
        stale_record = self.read_active_lock()
        if stale_record is not None:
            logger.warning(
                "Tentativa bloqueada por lock compartilhado. arquivo=%s usuario=%s maquina=%s started_at=%s",
                self.lock_file,
                stale_record.user,
                stale_record.machine,
                stale_record.started_at,
            )
            return False, stale_record

        now = db_now()
        record = LockRecord(
            token=uuid.uuid4().hex,
            user=getpass.getuser(),
            machine=socket.gethostname(),
            started_at=now,
            expires_at=now + timedelta(minutes=settings.nfse_lock_timeout_minutes),
            query_type=query_type,
            date_from=date_from,
            date_to=date_to,
        )

        try:
            with self.lock_file.open("x", encoding="utf-8") as handle:
                json.dump(record.to_payload(), handle, ensure_ascii=True, indent=2)
        except FileExistsError:
            active_record = self.read_active_lock()
            return False, active_record or record

        logger.info(
            "Lock criado. arquivo=%s usuario=%s maquina=%s tipo=%s periodo=%s..%s expira_em=%s",
            self.lock_file,
            record.user,
            record.machine,
            record.query_type,
            record.date_from,
            record.date_to,
            record.expires_at,
        )
        return True, record

    def release(self, token: str | None) -> None:
        """Remove the lock only if it still belongs to the current execution."""
        if not token or not self.lock_file.exists():
            return

        current = self._read_lock_file()
        if current is None or current.token != token:
            return

        try:
            self.lock_file.unlink()
        except FileNotFoundError:
            return
        logger.info("Lock removido. arquivo=%s token=%s", self.lock_file, token)

    def read_active_lock(self) -> LockRecord | None:
        """Return the current lock when it is still valid."""
        record = self._read_lock_file()
        if record is None:
            return None

        if record.expires_at <= db_now():
            try:
                self.lock_file.unlink()
            except FileNotFoundError:
                pass
            logger.warning("Lock expirado removido automaticamente. arquivo=%s", self.lock_file)
            return None

        return record

    def _read_lock_file(self) -> LockRecord | None:
        if not self.lock_file.exists():
            return None

        try:
            payload = json.loads(self.lock_file.read_text(encoding="utf-8"))
            return LockRecord.from_payload(payload)
        except (OSError, ValueError, KeyError):
            return None

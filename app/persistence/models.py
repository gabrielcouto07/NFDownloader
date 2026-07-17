"""Credential-free records for future local history."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class OperationRecord:
    id: int | None
    operation_type: str
    date_from: str
    date_to: str
    formats: str
    destination: str
    status: str
    started_at: datetime
    finished_at: datetime | None = None


@dataclass(frozen=True)
class OperationItemRecord:
    id: int | None
    operation_id: int
    portal_id: str | None
    note_number: str | None
    situation: str | None
    xml_status: str
    pdf_status: str
    error_message: str | None = None

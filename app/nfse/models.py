"""Normalized fiscal metadata independent from XML layout versions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum


class DocumentDirection(str, Enum):
    RECEIVED = "recebida"
    ISSUED = "emitida"
    UNDEFINED = "indefinida"


@dataclass(frozen=True)
class Party:
    cnpj: str | None = None
    name: str | None = None


@dataclass(frozen=True)
class ParsedNfse:
    official_identifier: str | None
    access_key: str | None
    document_number: str | None
    series: str | None
    generated_at: datetime | None
    issue_date: date | None
    competence: str | None
    issuer: Party
    recipient: Party
    intermediary: Party
    service_value: Decimal | None
    situation: str | None
    is_cancelled: bool
    municipality: str | None
    layout_version: str | None
    ibs_cbs_present: bool
    event_type: str | None = None


@dataclass(frozen=True)
class Classification:
    direction: DocumentDirection
    reason: str

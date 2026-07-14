"""Catalog records and conservative coverage results."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum

from app.nfse.models import DocumentDirection


@dataclass(frozen=True)
class CursorRecord:
    id: int
    company_cnpj: str
    environment: str
    last_committed_nsu: int
    blocked_until: datetime | None
    last_http_status: int | None
    last_error_code: str | None
    last_success_at: datetime | None


@dataclass(frozen=True)
class InboxBatchRecord:
    id: int
    requested_nsu: int
    first_nsu: int | None
    last_nsu: int | None
    next_nsu: int
    raw_payload_path: str
    status: str
    attempts: int


@dataclass(frozen=True)
class CatalogDocument:
    id: int
    company_cnpj: str
    environment: str
    nsu: int | None
    access_key: str | None
    document_number: str | None
    series: str | None
    issue_date: date | None
    generated_at: datetime | None
    competence: str | None
    direction: DocumentDirection
    issuer_cnpj: str | None
    issuer_name: str | None
    recipient_cnpj: str | None
    recipient_name: str | None
    intermediary_cnpj: str | None
    intermediary_name: str | None
    service_value: Decimal | None
    situation: str | None
    is_cancelled: bool
    xml_cache_path: str | None
    official_pdf_cache_path: str | None
    xml_sha256: str | None
    pdf_sha256: str | None


@dataclass(frozen=True)
class CatalogCoverage:
    company_cnpj: str
    environment: str
    first_contiguous_nsu: int | None
    last_contiguous_nsu: int | None
    earliest_document_date: date | None
    latest_document_date: date | None
    last_sync_at: datetime | None
    initial_load_completed: bool
    continuous: bool
    warnings: tuple[str, ...]


class CoverageStatus(str, Enum):
    FULL = "full"
    PARTIAL = "partial"
    OUTSIDE = "outside"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class CoverageAssessment:
    status: CoverageStatus
    message: str
    coverage: CatalogCoverage | None


@dataclass(frozen=True)
class ProcessingSummary:
    read: int = 0
    cataloged: int = 0
    unsupported: int = 0
    failed: int = 0


@dataclass(frozen=True)
class SyncSummary:
    batches: int
    documents_read: int
    documents_cataloged: int
    unsupported: int
    failed: int
    reached_current_end: bool
    cancelled: bool

"""Portal note preview model; fields may be absent in the visual table."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal


@dataclass(frozen=True)
class PortalNote:
    portal_id: str | None = None
    portal_key: str | None = None
    detail_url: str | None = None
    row_signature: str | None = None
    note_number: str | None = None
    generated_at: datetime | None = None
    issue_date: date | None = None
    issuer_name: str | None = None
    issuer_cnpj: str | None = None
    recipient_name: str | None = None
    recipient_cnpj: str | None = None
    competence: str | None = None
    service_value: Decimal | None = None
    situation: str | None = None
    is_cancelled: bool = False
    source_page: int | None = None
    row_index: int | None = None
    visual_position: int | None = None
    xml_available: bool | None = None
    pdf_available: bool | None = None

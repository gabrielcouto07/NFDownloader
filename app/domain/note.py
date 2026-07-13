"""Portal note preview model; fields may be absent in the visual table."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class PortalNote:
    portal_id: str | None = None
    note_number: str | None = None
    generated_on: date | None = None
    issued_on: date | None = None
    issuer_name: str | None = None
    issuer_cnpj: str | None = None
    competence: str | None = None
    amount: Decimal | None = None
    situation: str | None = None
    is_cancelled: bool = False
    xml_available: bool | None = None
    pdf_available: bool | None = None

"""Typed representation of the official contributor distribution payload."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class ProcessingStatus(str, Enum):
    REJECTION = "REJEICAO"
    NO_DOCUMENTS = "NENHUM_DOCUMENTO_LOCALIZADO"
    DOCUMENTS_FOUND = "DOCUMENTOS_LOCALIZADOS"


class AdnDocumentType(str, Enum):
    NONE = "NENHUM"
    DPS = "DPS"
    EVENT_REQUEST = "PEDIDO_REGISTRO_EVENTO"
    NFSE = "NFSE"
    EVENT = "EVENTO"
    CNC = "CNC"
    UNSUPPORTED = "UNSUPPORTED"


@dataclass(frozen=True)
class AdnMessage:
    code: str | None
    description: str | None
    complement: str | None
    parameters: tuple[str, ...] = ()


@dataclass(frozen=True)
class AdnDocumentItem:
    nsu: int | None
    access_key: str | None
    document_type: AdnDocumentType
    raw_document_type: str
    event_type: str | None
    encoded_xml: str | None
    generated_at: datetime | None


@dataclass(frozen=True)
class AdnBatchResponse:
    requested_nsu: int
    http_status: int
    processing_status: ProcessingStatus
    items: tuple[AdnDocumentItem, ...]
    alerts: tuple[AdnMessage, ...]
    errors: tuple[AdnMessage, ...]
    environment: str | None
    application_version: str | None
    processed_at: datetime | None
    raw_payload: bytes

    @property
    def first_nsu(self) -> int | None:
        values = [item.nsu for item in self.items if item.nsu is not None]
        return min(values) if values else None

    @property
    def last_nsu(self) -> int | None:
        values = [item.nsu for item in self.items if item.nsu is not None]
        return max(values) if values else None

    @property
    def next_nsu(self) -> int:
        return (self.last_nsu + 1) if self.last_nsu is not None else self.requested_nsu

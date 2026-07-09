"""
Pydantic schemas for API input and output.
"""

from datetime import date, datetime
from typing import Any
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.constants import normalize_nfse_query_type
from app.utils import parse_date_input


class DocumentBase(BaseModel):
    """Base document payload."""

    nsu: str
    access_key: Optional[str] = None
    schema_name: Optional[str] = None
    document_type: Optional[str] = None
    document_family: str
    file_format: str
    issuer_cnpj: Optional[str] = None
    issuer_name: Optional[str] = None
    recipient_cnpj: Optional[str] = None
    recipient_name: Optional[str] = None
    issue_date: Optional[datetime] = None


class DocumentResponse(DocumentBase):
    """Document API response."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    file_path: str
    file_name: str
    status: str
    received_at: datetime
    created_at: datetime


class AppStateResponse(BaseModel):
    """App state API response."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    last_nsu: str
    last_max_nsu: str
    last_nsu_consumed: str
    last_max_nsu_seen: str
    last_sync_at: Optional[datetime] = None
    last_cstat: Optional[str] = None
    last_message: Optional[str] = None
    sefaz_blocked_until: Optional[datetime] = None
    local_blocked_until: Optional[datetime] = None
    nsu_no_docs_blocked_until: Optional[datetime] = None
    sefaz_consumo_indevido_blocked_until: Optional[datetime] = None
    state_updated_at: Optional[datetime] = None
    last_error_code: Optional[str] = None
    last_error_message: Optional[str] = None
    last_sync_state: Optional[str] = None
    nsu_inconsistent: bool


class NfseProcessResult(BaseModel):
    """Per-NFS-e persistence result returned to the frontend."""

    nfse_key: str
    numero: str
    tomador: str
    data_emissao: str
    xml_status: str
    pdf_status: str
    pdf_unavailable_reason: Optional[str] = None


class SyncResponse(BaseModel):
    """Manual sync API response."""

    success: bool
    message: str
    documents_found: int
    documents_saved: int
    cstat: Optional[str] = None
    next_nsu: Optional[str] = None
    error_code: Optional[str] = None
    error_details: Optional[str] = None
    details: Optional[dict[str, Any]] = None
    blocked_until: Optional[datetime] = None
    blocked_reason: Optional[str] = None
    seconds_remaining: Optional[int] = None
    next_safe_at: Optional[datetime] = None
    estimated_files: Optional[int] = None
    recent_real_requests: Optional[int] = None
    safe_requests_remaining: Optional[int] = None
    alert_level: Optional[str] = None
    sync_state: Optional[str] = None
    documents_failed: int = 0
    documents_skipped: int = 0
    xml_saved: int = 0
    pdf_saved: int = 0
    pdf_fallback_saved: int = 0
    documents_read: int = 0
    docs_in_period: int = 0
    documents_outside_period: int = 0
    storage_path: Optional[str] = None
    saved_locations: list[str] = Field(default_factory=list)
    caminho_xml: Optional[str] = None
    caminho_pdf: Optional[str] = None
    caminhos_xml: list[str] = Field(default_factory=list)
    caminhos_pdf: list[str] = Field(default_factory=list)
    batches_processed: int = 0
    last_nsu: Optional[str] = None
    integration_status: Optional[str] = None
    pdf_strategy: Optional[str] = None
    warnings: list[str] = Field(default_factory=list)
    stop_reason: Optional[str] = None
    query_type: Optional[str] = None
    period_from: Optional[str] = None
    period_to: Optional[str] = None
    batch_date_min: Optional[str] = None
    batch_date_max: Optional[str] = None
    progress_status: Optional[str] = None
    progress_message: Optional[str] = None
    summary_lines: list[str] = Field(default_factory=list)
    nfse_results: list[NfseProcessResult] = Field(default_factory=list)


class NsuResetRequest(BaseModel):
    """Administrative manual recovery payload for NSU state."""

    confirm: bool = False
    target_nsu: str = "0"
    reason: Optional[str] = None
    query_type: str = Field(default="recebidas", alias="tipo")

    @field_validator("query_type", mode="before")
    @classmethod
    def _normalize_reset_query_type(cls, value):
        return normalize_nfse_query_type(value)


class NsuResetResponse(BaseModel):
    """Administrative response after a manual NSU reset."""

    success: bool
    message: str
    current_nsu: str
    max_nsu: str
    sync_state: Optional[str] = None


class LockStatusResponse(BaseModel):
    """Current shared lock status."""

    locked: bool
    acquired_at: Optional[datetime] = None
    age_minutes: float


class SyncRequest(BaseModel):
    """NFS-e oriented pre-download filter payload."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    date_from: Optional[date] = Field(default=None, alias="data_inicial")
    date_to: Optional[date] = Field(default=None, alias="data_final")
    query_type: str = Field(default="recebidas", alias="tipo")
    download_xml: bool = Field(default=True, alias="baixar_xml")
    download_pdf: bool = Field(default=False, alias="baixar_pdf")
    search_text: Optional[str] = Field(default=None, alias="termo_busca")

    @model_validator(mode="before")
    @classmethod
    def _map_legacy_payload(cls, value):
        if not isinstance(value, dict):
            return value

        payload = dict(value)

        if "tipo" not in payload:
            legacy_type = payload.get("tipo_documental") or payload.get("situacao")
            if legacy_type:
                payload["tipo"] = legacy_type

        if "termo_busca" not in payload:
            for key in ("texto_livre", "emitente", "destinatario", "issuer", "recipient", "search_text"):
                if payload.get(key):
                    payload["termo_busca"] = payload[key]
                    break

        return payload

    @field_validator("date_from", "date_to", mode="before")
    @classmethod
    def _parse_frontend_dates(cls, value):
        return parse_date_input(value)

    @field_validator("query_type", mode="before")
    @classmethod
    def _normalize_query_type(cls, value):
        return normalize_nfse_query_type(value)


class SyncDownloadRequest(BaseModel):
    """Public date-range download request payload."""

    model_config = ConfigDict(extra="ignore")

    date_from: date
    date_to: date
    query_type: str = Field(default="emitidas")
    formats: list[str] = Field(default_factory=lambda: ["XML", "PDF"])

    @field_validator("query_type", mode="before")
    @classmethod
    def _normalize_download_query_type(cls, value):
        return normalize_nfse_query_type(value or "emitidas")

    @field_validator("formats", mode="before")
    @classmethod
    def _normalize_formats(cls, value):
        if value in (None, ""):
            return ["XML", "PDF"]
        if isinstance(value, str):
            value = [value]
        normalized = [str(item).strip().upper() for item in value if str(item).strip()]
        return normalized or ["XML", "PDF"]


class SyncDownloadStatusResponse(BaseModel):
    """Current async download job status."""

    job_id: str
    status: str
    downloaded: int
    errors: list[str] = Field(default_factory=list)
    started_at: datetime
    finished_at: Optional[datetime] = None


class DocumentsListResponse(BaseModel):
    """Paginated documents list response."""

    total: int
    documents: list[DocumentResponse]


class PdfRegenerationRequest(BaseModel):
    """Request payload for local PDF regeneration from saved XML files."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    query_type: str = Field(default="ambos", alias="tipo")
    date_from: Optional[date] = Field(default=None, alias="data_inicial")
    date_to: Optional[date] = Field(default=None, alias="data_final")
    force: bool = False
    only_invalid: bool = True

    @field_validator("query_type", mode="before")
    @classmethod
    def _normalize_pdf_regeneration_type(cls, value):
        candidate = str(value or "ambos").strip().lower()
        if candidate in {"ambos", "todas", "todos"}:
            return "ambos"
        return normalize_nfse_query_type(candidate)

    @field_validator("date_from", "date_to", mode="before")
    @classmethod
    def _parse_regeneration_dates(cls, value):
        return parse_date_input(value)


class PdfRegenerationResponse(BaseModel):
    """Summary returned after local PDF regeneration."""

    success: bool
    message: str
    xmls_found: int
    pdfs_valid_kept: int
    pdfs_missing_generated: int
    pdfs_invalid_replaced: int
    pdfs_force_regenerated: int
    pdfs_quarantined: int
    errors: list[str] = Field(default_factory=list)
    generated_paths: list[str] = Field(default_factory=list)
    quarantined_paths: list[str] = Field(default_factory=list)

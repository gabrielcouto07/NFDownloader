"""
ORM models for the local SQLite database.
"""

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text

from app.database import Base


class AppState(Base):
    """Persistent sync cursor and last execution metadata."""

    __tablename__ = "app_state"

    id = Column(Integer, primary_key=True, index=True)
    company_cnpj = Column(String(32), nullable=True, index=True)
    mode = Column(String(10), nullable=False, default="MOCK")
    sefaz_env = Column(String(20), nullable=True)
    last_nsu = Column(String(15), nullable=False, default="0")
    last_max_nsu = Column(String(15), nullable=False, default="0")
    last_nsu_consumed = Column(String(15), nullable=False, default="0")
    last_max_nsu_seen = Column(String(15), nullable=False, default="0")
    last_sync_at = Column(DateTime, nullable=True)
    last_cstat = Column(String(3), nullable=True)
    last_message = Column(Text, nullable=True)
    sefaz_blocked_until = Column(DateTime, nullable=True)
    local_blocked_until = Column(DateTime, nullable=True)
    nsu_no_docs_blocked_until = Column(DateTime, nullable=True)
    sefaz_consumo_indevido_blocked_until = Column(DateTime, nullable=True)
    state_updated_at = Column(DateTime, nullable=True)
    last_error_code = Column(String(50), nullable=True)
    last_error_message = Column(Text, nullable=True)
    last_sync_state = Column(String(50), nullable=True)
    nsu_inconsistent = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class NfseCursorState(Base):
    """Persist the last sequentially consumed NSU per CNPJ/type/environment."""

    __tablename__ = "nfse_cursor_state"

    id = Column(Integer, primary_key=True, index=True)
    company_cnpj = Column(String(32), nullable=False, index=True)
    query_type = Column(String(20), nullable=False, index=True)
    sefaz_env = Column(String(20), nullable=False, index=True)
    last_consumed_nsu = Column(String(15), nullable=False, default="0")
    last_batch_docs = Column(Integer, nullable=False, default=0)
    last_batch_min_date = Column(DateTime, nullable=True)
    last_batch_max_date = Column(DateTime, nullable=True)
    batches_processed = Column(Integer, nullable=False, default=0)
    documents_read = Column(Integer, nullable=False, default=0)
    documents_in_period = Column(Integer, nullable=False, default=0)
    last_stop_reason = Column(String(50), nullable=True)
    last_rate_limited = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class Document(Base):
    """Indexed fiscal document or companion file saved on disk."""

    __tablename__ = "documents"

    id = Column(Integer, primary_key=True, index=True)
    nsu = Column(String(15), nullable=False, index=True)
    access_key = Column(String(64), nullable=True, index=True)
    schema_name = Column(String(50), nullable=True)
    document_type = Column(String(20), nullable=True)
    document_family = Column(String(10), nullable=False, default="NFE", index=True)
    file_format = Column(String(10), nullable=False, default="XML", index=True)
    issuer_cnpj = Column(String(32), nullable=True, index=True)
    issuer_name = Column(String(120), nullable=True)
    recipient_cnpj = Column(String(32), nullable=True, index=True)
    recipient_name = Column(String(120), nullable=True)
    issue_date = Column(DateTime, nullable=True, index=True)
    received_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    file_path = Column(String(500), nullable=False)
    file_name = Column(String(150), nullable=False)
    status = Column(String(30), nullable=False, default="autorizada", index=True)
    raw_xml_type = Column(String(30), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class SyncLog(Base):
    """Execution history for manual and future automatic syncs."""

    __tablename__ = "sync_logs"

    id = Column(Integer, primary_key=True, index=True)
    started_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    finished_at = Column(DateTime, nullable=True)
    mode = Column(String(10), nullable=False, default="MOCK")
    company_cnpj = Column(String(32), nullable=True, index=True)
    sefaz_env = Column(String(20), nullable=True, index=True)
    status = Column(String(20), nullable=False, default="em_progresso")
    cstat = Column(String(3), nullable=True)
    message = Column(Text, nullable=True)
    documents_found = Column(Integer, nullable=False, default=0)
    documents_saved = Column(Integer, nullable=False, default=0)
    error_details = Column(Text, nullable=True)
    sync_state = Column(String(50), nullable=True)
    requested_nsu = Column(String(15), nullable=True)
    response_ult_nsu = Column(String(15), nullable=True)
    response_max_nsu = Column(String(15), nullable=True)
    documents_seen = Column(Integer, nullable=False, default=0)
    endpoint = Column(Text, nullable=True)
    filters_json = Column(Text, nullable=True)
    state_before = Column(Text, nullable=True)
    state_after = Column(Text, nullable=True)

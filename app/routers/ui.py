"""
HTML interface routes.
"""

from __future__ import annotations

import inspect
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import settings
from app.constants import NFSE_QUERY_TYPE_OPTIONS
from app.database import get_db
from app.models import Document, SyncLog
from app.cert_handler import CertificateHandler
from app.services.nfse_service import NfseService
from app.services.sync_worker import sync_worker
from app.utils import format_datetime_br, get_logging_status

router = APIRouter()

TEMPLATES_DIR = Path(__file__).resolve().parent.parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

_TEMPLATE_RESPONSE_PARAMS = inspect.signature(templates.TemplateResponse).parameters


def _format_timestamp(value) -> str:
    """Format timestamps for the UI."""
    return format_datetime_br(value, include_seconds=True)


def _base_context(request: Request) -> dict:
    return {
        "request": request,
        "app_name": settings.app_name,
        "mode_label": settings.mode_label(),
        "runtime_mode_label": settings.runtime_mode(),
        "sefaz_env_label": f"NFS-e {settings.sefaz_env.upper()}",
        "sefaz_env_class": f"env-{settings.sefaz_env}",
        "server_address": f"http://{settings.app_host}:{settings.app_port}",
    }


def _render_template(request: Request, template_name: str, context: dict | None = None) -> HTMLResponse:
    """Render templates in a way that is compatible with multiple Starlette versions."""
    payload = {
        **(context or {}),
        "request": request,
    }

    if "request" in _TEMPLATE_RESPONSE_PARAMS:
        return templates.TemplateResponse(
            request=request,
            name=template_name,
            context=payload,
        )

    return templates.TemplateResponse(
        template_name,
        payload,
    )


@router.get("/", response_class=HTMLResponse, tags=["Pages"])
async def index(request: Request, db: Session = Depends(get_db)):
    """Compact NFS-e operational dashboard."""
    service = NfseService(db)
    cert_status = CertificateHandler(settings).health_payload()
    integration_info = service.client_summary()
    runtime_snapshot = service.ui_runtime_snapshot()
    worker_status = sync_worker.status()
    last_sync_query = db.query(SyncLog).order_by(SyncLog.started_at.desc())
    last_sync = last_sync_query.first()

    total_docs = db.query(Document).filter(Document.document_family == "NFSE").count()
    total_xml = db.query(Document).filter(Document.document_family == "NFSE", Document.file_format == "XML").count()
    total_pdf = db.query(Document).filter(Document.document_family == "NFSE", Document.file_format == "PDF").count()
    total_errors = db.query(SyncLog).filter(SyncLog.status == "erro").count()
    recent_documents = (
        db.query(Document)
        .filter(Document.document_family == "NFSE")
        .order_by(Document.issue_date.desc().nullslast(), Document.created_at.desc())
        .limit(8)
        .all()
    )
    logging_status = get_logging_status()

    context = {
        **_base_context(request),
        "runtime_mode": settings.runtime_mode(),
        "database_path": str(settings.resolve_path(settings.sqlite_db_path)),
        "storage_path": str(settings.get_nfse_root_path()),
        "cert_subject_cnpj": cert_status.get("cert_subject_cnpj"),
        "log_file_path": logging_status.get("log_file"),
        "log_writable": logging_status.get("log_writable"),
        "last_sync_timestamp": _format_timestamp(
            last_sync.finished_at if last_sync and last_sync.finished_at else (last_sync.started_at if last_sync else None)
        ),
        "last_sync_status": last_sync.status if last_sync else "aguardando",
        "last_sync_found": last_sync.documents_found if last_sync else 0,
        "last_sync_saved": last_sync.documents_saved if last_sync else 0,
        "last_message": (
            (last_sync.message if last_sync else None)
            or "Fluxo NFS-e pronto para consultar notas recebidas."
        ),
        "total_docs": total_docs,
        "total_xml": total_xml,
        "total_pdf": total_pdf,
        "total_errors": total_errors,
        "query_type_options": NFSE_QUERY_TYPE_OPTIONS,
        "integration_label": integration_info["service_label"],
        "integration_docs_url": integration_info["docs_url"],
        "recent_documents": recent_documents,
        "nfse_rate_limit_active": runtime_snapshot["rate_limit_active"],
        "nfse_rate_limit_until": runtime_snapshot["rate_limit_until"],
        "nfse_rate_limit_message": runtime_snapshot["rate_limit_message"],
        "nfse_query_in_progress": runtime_snapshot["query_in_progress"],
        "nfse_download_disabled": runtime_snapshot["download_disabled"],
        "nfse_lock_message": runtime_snapshot["lock_message"],
        "nfse_progress_status": runtime_snapshot["progress_status"],
        "nfse_progress_message": runtime_snapshot["progress_message"],
        "nfse_progress_next_nsu": runtime_snapshot["progress_next_nsu"],
        "nfse_progress_last_interval_start": runtime_snapshot["progress_last_interval_start"],
        "nfse_progress_last_interval_end": runtime_snapshot["progress_last_interval_end"],
        "worker_status": worker_status,
    }
    return _render_template(request, "index.html", context)


@router.get("/documents/view", response_class=HTMLResponse, tags=["Pages"])
async def documents_page(request: Request, db: Session = Depends(get_db)):
    """Operational NFS-e grid screen."""
    service = NfseService(db)
    integration_info = service.client_summary()
    context = {
        **_base_context(request),
        "total_docs": db.query(Document).filter(Document.document_family == "NFSE").count(),
        "query_params": dict(request.query_params),
        "storage_path": str(settings.get_nfse_root_path()),
        "query_type_options": NFSE_QUERY_TYPE_OPTIONS,
        "integration_label": integration_info["service_label"],
        "integration_docs_url": integration_info["docs_url"],
    }
    return _render_template(request, "documents.html", context)

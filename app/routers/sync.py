"""
Routes for manual synchronization.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import uuid

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.orm import Session

from app.cert_handler import CertificateHandler
from app.config import settings
from app.database import SessionLocal, get_db
from app.schemas import (
    LockStatusResponse,
    NsuResetRequest,
    NsuResetResponse,
    SyncDownloadRequest,
    SyncDownloadStatusResponse,
    SyncRequest,
    SyncResponse,
)
from app.services.nfse_service import reset_manual_nfse_nsu_state, run_manual_nfse_sync
from app.services.lock_service import LockService
from app.services.sync_worker import sync_worker
from app.utils import db_now, logger

router = APIRouter()
lock_service = LockService()


def _route_error_details(*, payload: SyncRequest, exc: Exception) -> dict[str, str | None]:
    cert_payload = CertificateHandler(settings).health_payload()
    return {
        "query_type": payload.query_type,
        "date_from": payload.date_from.isoformat() if payload.date_from else None,
        "date_to": payload.date_to.isoformat() if payload.date_to else None,
        "environment": settings.sefaz_env,
        "certificate_cnpj": cert_payload.get("cert_subject_cnpj"),
        "exception_type": type(exc).__name__,
        "technical_message": str(exc),
        "log_hint": str(settings.get_log_file_path()),
    }


@dataclass
class DownloadJobState:
    job_id: str
    status: str = "running"
    downloaded: int = 0
    errors: list[str] = field(default_factory=list)
    started_at: datetime = field(default_factory=db_now)
    finished_at: datetime | None = None
    task: asyncio.Task | None = None


download_jobs: dict[str, DownloadJobState] = {}


@router.get("/status")
async def sync_status() -> dict:
    """Return background worker and persisted cursor status."""
    return sync_worker.status()


@router.post("/start")
async def start_sync(payload: SyncRequest | None = Body(default=None)) -> dict:
    """Start the background operational NFS-e synchronizer."""
    resolved_payload = payload or SyncRequest(download_xml=True, download_pdf=True)
    logger.info("Solicitada sincronizacao em segundo plano. tipo=%s", resolved_payload.query_type)
    return await sync_worker.start(resolved_payload)


@router.post("/stop")
async def stop_sync() -> dict:
    """Request a safe worker stop."""
    logger.info("Solicitada parada da sincronizacao em segundo plano")
    return await sync_worker.stop()


@router.post("/download", status_code=202)
async def start_download(payload: SyncDownloadRequest) -> dict:
    """Start a date-range download job asynchronously."""
    if payload.date_from > payload.date_to:
        raise HTTPException(status_code=422, detail="date_from must be less than or equal to date_to")

    if (payload.date_to - payload.date_from).days + 1 > settings.real_max_period_days:
        raise HTTPException(status_code=422, detail="Date range too large. Maximum is 31 days per request.")

    job_id = uuid.uuid4().hex
    job_state = DownloadJobState(job_id=job_id)
    download_jobs[job_id] = job_state
    job_state.task = asyncio.create_task(_run_download_job(job_state, payload))

    logger.info(
        "Download assinc iniciado. job_id=%s periodo=%s..%s tipo=%s formatos=%s",
        job_id,
        payload.date_from,
        payload.date_to,
        payload.query_type,
        payload.formats,
    )
    return {"job_id": job_id, "status": "started", "message": "Download initiated"}


@router.get("/download/{job_id}", response_model=SyncDownloadStatusResponse)
async def download_status(job_id: str) -> SyncDownloadStatusResponse:
    """Return the current status of a download job."""
    job_state = download_jobs.get(job_id)
    if job_state is None:
        raise HTTPException(status_code=404, detail="Download job not found")

    return SyncDownloadStatusResponse(
        job_id=job_state.job_id,
        status=job_state.status,
        downloaded=job_state.downloaded,
        errors=job_state.errors,
        started_at=job_state.started_at,
        finished_at=job_state.finished_at,
    )


@router.get("/lock-status", response_model=LockStatusResponse)
async def lock_status() -> LockStatusResponse:
    """Return the current shared lock status."""
    return LockStatusResponse(**lock_service.get_lock_status())


async def _run_download_job(job_state: DownloadJobState, payload: SyncDownloadRequest) -> None:
    session = SessionLocal()
    try:
        filters = SyncRequest(
            date_from=payload.date_from,
            date_to=payload.date_to,
            query_type=payload.query_type,
            download_xml="XML" in payload.formats,
            download_pdf="PDF" in payload.formats,
        )
        result = await run_manual_nfse_sync(session, filters)
        job_state.downloaded = result.documents_saved
        if result.warnings:
            job_state.errors.extend(result.warnings)
        if result.error_details and result.error_details not in job_state.errors:
            job_state.errors.append(result.error_details)
        if result.success and result.documents_failed == 0 and not job_state.errors:
            job_state.status = "done"
        else:
            job_state.status = "error" if result.documents_failed > 0 or not result.success else "done"
    except Exception as exc:
        job_state.status = "error"
        job_state.errors.append(str(exc))
        logger.error("Erro no job de download %s: %s", job_state.job_id, exc, exc_info=True)
    finally:
        job_state.finished_at = db_now()
        session.close()


@router.post("/reset-confirmed", response_model=NsuResetResponse)
async def reset_confirmed(
    payload: NsuResetRequest,
    db: Session = Depends(get_db),
) -> NsuResetResponse:
    """Stop the worker and execute an explicit NSU reset."""
    await sync_worker.stop()
    logger.warning("Reset confirmado de NSU solicitado pelo painel operacional")
    try:
        return reset_manual_nfse_nsu_state(db, payload)
    except Exception as exc:
        logger.error("Erro durante reset confirmado de NSU: %s", exc, exc_info=True)
        return NsuResetResponse(
            success=False,
            message=f"Erro durante reset confirmado de NSU: {exc}",
            current_nsu="000000000000000",
            max_nsu="000000000000000",
            sync_state=None,
        )


@router.post("/manual", response_model=SyncResponse)
async def manual_sync(
    payload: SyncRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> SyncResponse:
    """Run the main NFS-e download flow with the optional filter payload."""
    resolved_payload = payload or SyncRequest()
    active_lock = lock_service.read_active_lock()
    if active_lock is not None:
        lock_age_minutes = (db_now() - active_lock.started_at).total_seconds() / 60
        if lock_age_minutes > 10:
            logger.warning(
                "Lock com mais de 10 minutos detectado no download manual. Liberando automaticamente. arquivo=%s usuario=%s maquina=%s started_at=%s age_minutes=%.2f",
                lock_service.lock_file,
                active_lock.user,
                active_lock.machine,
                active_lock.started_at,
                lock_age_minutes,
            )
            lock_service.force_release_all_locks()

    logger.info(
        "Download manual iniciado. periodo=%s..%s tipo=%s xml=%s pdf=%s",
        resolved_payload.date_from,
        resolved_payload.date_to,
        resolved_payload.query_type,
        resolved_payload.download_xml,
        resolved_payload.download_pdf,
    )

    try:
        result = await run_manual_nfse_sync(db, resolved_payload)
        return result
    except Exception as exc:
        details = _route_error_details(payload=resolved_payload, exc=exc)
        logger.error(
            "Falha inesperada na rota /sync/manual. query_type=%s periodo=%s..%s ambiente=%s cert_cnpj=%s exception_type=%s message=%s",
            details["query_type"],
            details["date_from"],
            details["date_to"],
            details["environment"],
            details["certificate_cnpj"],
            details["exception_type"],
            details["technical_message"],
            exc_info=True,
        )
        return SyncResponse(
            success=False,
            message="Falha inesperada ao processar a consulta manual de NFS-e.",
            documents_found=0,
            documents_saved=0,
            error_code="UNHANDLED_RUNTIME_ERROR",
            error_details="UNHANDLED_RUNTIME_ERROR",
            details=details,
            alert_level="error",
            sync_state="NFSE_INTERNAL_ERROR",
        )


@router.post("/admin/reset-nsu", response_model=NsuResetResponse)
async def admin_reset_nsu(
    payload: NsuResetRequest,
    db: Session = Depends(get_db),
) -> NsuResetResponse:
    """Execute a manual, explicit NSU state recovery."""
    logger.warning("Recuperacao administrativa de NSU solicitada")

    try:
        return reset_manual_nfse_nsu_state(db, payload)
    except Exception as exc:
        logger.error("Erro durante reset administrativo de NSU: %s", exc, exc_info=True)
        return NsuResetResponse(
            success=False,
            message=f"Erro durante reset administrativo de NSU: {exc}",
            current_nsu="000000000000000",
            max_nsu="000000000000000",
            sync_state=None,
        )

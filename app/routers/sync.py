"""
Routes for manual synchronization.
"""

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas import NsuResetRequest, NsuResetResponse, SyncRequest, SyncResponse
from app.services.nfse_service import reset_manual_nfse_nsu_state, run_manual_nfse_sync
from app.services.sync_worker import sync_worker
from app.utils import logger

router = APIRouter()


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
        logger.error("Erro durante o download manual de NFS-e: %s", exc, exc_info=True)
        return SyncResponse(
            success=False,
            message="Ocorreu um erro interno durante o download de NFS-e.",
            documents_found=0,
            documents_saved=0,
            error_details="NFSE_INTERNAL_ERROR",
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

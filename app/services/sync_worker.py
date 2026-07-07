"""Background NFS-e synchronization worker."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.config import settings
from app.database import SessionLocal
from app.models import Document
from app.schemas import SyncRequest, SyncResponse
from app.services.nfse_service import NfseService
from app.services.state_service import StateService
from app.utils import db_now, logger


STOP_STATUSES = {
    "periodo_alcancado_com_match",
    "periodo_alcancado_sem_match",
    "periodo_ultrapassado_sem_match",
}


@dataclass
class WorkerSnapshot:
    """In-memory operational snapshot exposed to the UI."""

    status: str = "parado"
    message: str = "Sincronizador parado."
    running: bool = False
    desired_query_type: str = "recebidas"
    desired_period_start: str | None = None
    desired_period_end: str | None = None
    started_at: datetime | None = None
    updated_at: datetime | None = None
    next_run_at: datetime | None = None
    stop_requested: bool = False
    last_error: str | None = None
    last_response: SyncResponse | None = None
    cycles_completed: int = 0
    total_xml_saved: int = 0
    total_pdf_saved: int = 0
    total_documents_read: int = 0
    warnings: list[str] = field(default_factory=list)


class NfseSyncWorker:
    """Run safe incremental NFS-e sync cycles in the background."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._stop_event = asyncio.Event()
        self._state_lock = asyncio.Lock()
        self._snapshot = WorkerSnapshot()
        self._state_service = StateService()

    async def start(self, payload: SyncRequest | None = None) -> dict:
        """Start the background loop and return immediately."""
        if not settings.nfse_background_sync_enabled:
            return self.status(extra_message="Sincronizacao em segundo plano desabilitada por configuracao.")

        resolved = payload or SyncRequest(download_xml=True, download_pdf=True)
        if self._task and not self._task.done():
            return self.status(extra_message="Sincronizacao ja esta em andamento.")

        self._stop_event = asyncio.Event()
        now = db_now()
        async with self._state_lock:
            self._snapshot = WorkerSnapshot(
                status="sincronizando",
                message="Sincronizacao em segundo plano iniciada.",
                running=True,
                desired_query_type=resolved.query_type,
                desired_period_start=resolved.date_from.isoformat() if resolved.date_from else None,
                desired_period_end=resolved.date_to.isoformat() if resolved.date_to else None,
                started_at=now,
                updated_at=now,
            )

        self._task = asyncio.create_task(self._run_loop(resolved))
        logger.info("Worker NFS-e iniciado em segundo plano. tipo=%s", resolved.query_type)
        return self.status()

    async def stop(self) -> dict:
        """Request a graceful stop after the current cycle/sleep."""
        self._stop_event.set()
        async with self._state_lock:
            self._snapshot.stop_requested = True
            self._snapshot.message = "Parada solicitada. O ciclo atual sera finalizado com seguranca."
            self._snapshot.updated_at = db_now()
            if not self._snapshot.running:
                self._snapshot.status = "parado"
                self._snapshot.message = "Sincronizador parado."
        return self.status()

    def status(self, *, extra_message: str | None = None) -> dict:
        """Return the latest in-memory and persisted sync status."""
        snapshot = self._snapshot
        query_type = snapshot.desired_query_type or "recebidas"
        nsu_state = self._state_service.get_nsu_state(
            company_cnpj=settings.company_cnpj,
            query_type=query_type,
            environment=settings.sefaz_env,
        )
        progress_state = self._state_service.get_sync_progress(
            company_cnpj=settings.company_cnpj,
            query_type=query_type,
            environment=settings.sefaz_env,
        )
        rate_limit_state = self._state_service.get_rate_limit(
            company_cnpj=settings.company_cnpj,
            environment=settings.sefaz_env,
        )

        db = SessionLocal()
        try:
            total_xml = db.query(Document).filter(Document.document_family == "NFSE", Document.file_format == "XML").count()
            total_pdf = db.query(Document).filter(Document.document_family == "NFSE", Document.file_format == "PDF").count()
            progress_message = (
                NfseService(db)._progress_status_message(progress_state)
                if progress_state is not None
                else None
            )
        finally:
            db.close()

        status = snapshot.status
        message = extra_message or snapshot.message
        if rate_limit_state is not None:
            status = "bloqueado"
            message = (
                "Sincronizacao pausada por rate limit da API oficial. "
                f"Nova chamada liberada em {rate_limit_state.remaining_seconds()} segundos."
            )

        last_response = snapshot.last_response
        return {
            "enabled": settings.nfse_background_sync_enabled,
            "status": status,
            "running": bool(self._task and not self._task.done()),
            "message": message,
            "cnpj": settings.company_cnpj,
            "environment": settings.sefaz_env,
            "query_type": query_type,
            "next_nsu": (
                progress_state.next_nsu
                if progress_state is not None
                else (nsu_state.next_nsu if nsu_state is not None else None)
            ),
            "last_nsu": nsu_state.last_nsu if nsu_state is not None else None,
            "last_batch_min_date": (
                nsu_state.last_batch_min_date.isoformat()
                if nsu_state is not None and nsu_state.last_batch_min_date
                else None
            ),
            "last_batch_max_date": (
                nsu_state.last_batch_max_date.isoformat()
                if nsu_state is not None and nsu_state.last_batch_max_date
                else None
            ),
            "desired_period_start": (
                progress_state.desired_period_start.isoformat()
                if progress_state is not None and progress_state.desired_period_start
                else snapshot.desired_period_start
            ),
            "desired_period_end": (
                progress_state.desired_period_end.isoformat()
                if progress_state is not None and progress_state.desired_period_end
                else snapshot.desired_period_end
            ),
            "progress_status": progress_state.status if progress_state is not None else None,
            "progress_message": progress_message,
            "blocked_until": rate_limit_state.blocked_until.isoformat() if rate_limit_state else None,
            "seconds_remaining": rate_limit_state.remaining_seconds() if rate_limit_state else None,
            "next_run_at": snapshot.next_run_at.isoformat() if snapshot.next_run_at else None,
            "cycles_completed": snapshot.cycles_completed,
            "xml_saved": snapshot.total_xml_saved,
            "pdf_saved": snapshot.total_pdf_saved,
            "documents_read": snapshot.total_documents_read,
            "total_xml": total_xml,
            "total_pdf": total_pdf,
            "last_error": snapshot.last_error,
            "last_response": last_response.model_dump(mode="json") if last_response else None,
            "warnings": snapshot.warnings[-10:],
        }

    async def shutdown(self) -> None:
        """Stop the task during application shutdown."""
        self._stop_event.set()
        if self._task and not self._task.done():
            try:
                await asyncio.wait_for(self._task, timeout=5)
            except asyncio.TimeoutError:
                self._task.cancel()

    async def _run_loop(self, payload: SyncRequest) -> None:
        while not self._stop_event.is_set():
            rate_limit_state = self._state_service.get_rate_limit(
                company_cnpj=settings.company_cnpj,
                environment=settings.sefaz_env,
            )
            if rate_limit_state is not None:
                await self._mark_blocked(rate_limit_state.blocked_until)
                return

            db = SessionLocal()
            try:
                response = await NfseService(db).run_download(
                    payload,
                    max_batches=max(1, int(settings.nfse_real_max_batches_per_cycle or 1)),
                )
            except Exception as exc:
                logger.error("Worker NFS-e falhou: %s", exc, exc_info=True)
                await self._mark_error(str(exc))
                return
            finally:
                db.close()

            await self._record_response(response)

            if self._stop_event.is_set():
                await self._mark_stopped("Sincronizacao parada pelo usuario.")
                return

            if response.sync_state == "NFSE_RATE_LIMITED" or response.blocked_until is not None:
                await self._mark_blocked(response.blocked_until)
                return

            if not response.success and response.sync_state not in {
                "NFSE_PROGRESS_PENDING_PERIOD",
                "NFSE_DOCS_OUTSIDE_PERIOD",
                "NFSE_PERIOD_SURPASSED_NO_MATCH",
            }:
                await self._mark_error(response.message)
                return

            if (
                settings.nfse_stop_when_reach_target_period
                and response.progress_status in STOP_STATUSES
            ):
                await self._mark_completed(response.message)
                return

            if settings.use_mock_sefaz:
                await self._mark_completed(response.message)
                return

            wait_seconds = max(1, int(settings.nfse_sync_interval_seconds or 75))
            await self._mark_sleeping(wait_seconds)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=wait_seconds)
            except asyncio.TimeoutError:
                continue

        await self._mark_stopped("Sincronizacao parada pelo usuario.")

    async def _record_response(self, response: SyncResponse) -> None:
        async with self._state_lock:
            self._snapshot.last_response = response
            self._snapshot.cycles_completed += 1
            self._snapshot.total_xml_saved += response.xml_saved
            self._snapshot.total_pdf_saved += response.pdf_saved
            self._snapshot.total_documents_read += response.documents_read
            self._snapshot.status = "sincronizando"
            self._snapshot.message = response.progress_message or response.message
            self._snapshot.updated_at = db_now()
            self._snapshot.next_run_at = None
            self._snapshot.warnings.extend(response.warnings)

    async def _mark_sleeping(self, seconds: int) -> None:
        async with self._state_lock:
            self._snapshot.status = "aguardando"
            self._snapshot.running = True
            self._snapshot.next_run_at = db_now() + timedelta(seconds=seconds)
            self._snapshot.message = f"Aguardando {seconds} segundos para a proxima chamada segura."
            self._snapshot.updated_at = db_now()

    async def _mark_completed(self, message: str) -> None:
        async with self._state_lock:
            self._snapshot.status = "concluido"
            self._snapshot.running = False
            self._snapshot.message = message or "Sincronizacao concluida."
            self._snapshot.next_run_at = None
            self._snapshot.updated_at = db_now()

    async def _mark_blocked(self, blocked_until: datetime | None) -> None:
        async with self._state_lock:
            self._snapshot.status = "bloqueado"
            self._snapshot.running = False
            self._snapshot.next_run_at = blocked_until
            self._snapshot.message = "Worker pausado por rate limit da API oficial."
            self._snapshot.updated_at = db_now()

    async def _mark_error(self, message: str) -> None:
        async with self._state_lock:
            self._snapshot.status = "erro"
            self._snapshot.running = False
            self._snapshot.last_error = message
            self._snapshot.message = message
            self._snapshot.next_run_at = None
            self._snapshot.updated_at = db_now()

    async def _mark_stopped(self, message: str) -> None:
        async with self._state_lock:
            self._snapshot.status = "parado"
            self._snapshot.running = False
            self._snapshot.stop_requested = False
            self._snapshot.message = message
            self._snapshot.next_run_at = None
            self._snapshot.updated_at = db_now()


sync_worker = NfseSyncWorker()

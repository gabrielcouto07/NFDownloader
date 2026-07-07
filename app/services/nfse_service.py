"""Operational NFS-e download orchestration for the home page and API."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import json
from pathlib import Path
from threading import Lock

from sqlalchemy.orm import Session

from app.clients.nfse_client import (
    NfseAuthenticationError,
    NfseBatchProgress,
    NfseClient,
    NfseClientError,
    NfseConfigurationError,
    NfseFetchResult,
    NfseRateLimitError,
    NfseRemoteDocument,
)
from app.config import settings
from app.constants import MAX_NFSE_PERIOD_DAYS, normalize_nfse_query_type
from app.models import AppState, Document, SyncLog
from app.schemas import NsuResetRequest, NsuResetResponse, SyncRequest, SyncResponse
from app.services.lock_service import LOCK_BUSY_MESSAGE, LockRecord, LockService
from app.services.pdf_service import PdfService
from app.services.state_service import NsuState, SyncProgressState, StateService
from app.services.storage_service import SaveOutcome, StorageService
from app.utils import db_now, format_block_until, get_runtime_identity, logger


NFSE_SYNC_GUARD = Lock()


@dataclass
class PersistStats:
    """Aggregate persistence counters for the final response."""

    xml_saved: int = 0
    pdf_saved: int = 0
    pdf_fallback_saved: int = 0
    pdf_rate_limited: int = 0
    documents_failed: int = 0
    existing_files: int = 0
    warnings: list[str] = field(default_factory=list)
    saved_paths: list[Path] = field(default_factory=list)
    xml_paths: list[Path] = field(default_factory=list)
    pdf_paths: list[Path] = field(default_factory=list)
    pdf_strategy_labels: set[str] = field(default_factory=set)

    @property
    def documents_saved(self) -> int:
        return self.xml_saved + self.pdf_saved

    @property
    def pdf_strategy_summary(self) -> str:
        if not self.pdf_strategy_labels:
            return "SEM_PDF"
        return ",".join(sorted(self.pdf_strategy_labels))


class NfseService:
    """Download, persist and report NFS-e documents."""

    DEFAULT_LOOKBACK_DAYS = 7

    def __init__(self, db: Session):
        self.db = db
        self.client = NfseClient()
        self.storage_service = StorageService()
        self.state_service = StateService()
        self.lock_service = LockService()
        self.pdf_service = PdfService()

    async def run_download(self, filters: SyncRequest | None = None, *, max_batches: int | None = None) -> SyncResponse:
        """Run the stateless on-demand NFS-e download flow."""
        if not NFSE_SYNC_GUARD.acquire(blocking=False):
            return self._busy_response("Ja existe uma consulta em andamento.")

        network_lock: LockRecord | None = None
        latest_progress: NfseBatchProgress | None = None
        latest_nsu_state: NsuState | None = None
        latest_progress_state: SyncProgressState | None = None
        try:
            normalized = self._normalize_filters(filters or SyncRequest())
            date_from, date_to = self._resolve_period(normalized)

            validation_error = self._validate_request(normalized, date_from=date_from, date_to=date_to)
            if validation_error:
                return validation_error

            sync_log = self._create_sync_log(normalized, date_from=date_from, date_to=date_to)
            app_state = self._get_or_create_app_state()
            rate_limit_state = self.state_service.get_rate_limit(
                company_cnpj=settings.company_cnpj,
                environment=settings.sefaz_env,
            )
            blocked_until = self._get_active_rate_limit_block_until(app_state)
            latest_nsu_state = self.state_service.get_nsu_state(
                company_cnpj=settings.company_cnpj,
                query_type=normalized.query_type,
                environment=settings.sefaz_env,
            )
            latest_progress_state = self.state_service.get_sync_progress(
                company_cnpj=settings.company_cnpj,
                query_type=normalized.query_type,
                environment=settings.sefaz_env,
            )
            if rate_limit_state is not None or blocked_until is not None:
                effective_blocked_until = rate_limit_state.blocked_until if rate_limit_state is not None else blocked_until
                block_reason = (
                    rate_limit_state.reason
                    if rate_limit_state is not None and rate_limit_state.reason
                    else "HTTP 429 - limite temporario da API oficial NFS-e"
                )
                message = (
                    self._build_rate_limit_message(effective_blocked_until)
                    if effective_blocked_until is not None
                    else "Consulta bloqueada temporariamente pela API oficial da NFS-e."
                )
                self._update_app_state_rate_limited(
                    app_state,
                    blocked_until=effective_blocked_until,
                    message=message,
                )
                return self._finish_with_block(
                    sync_log,
                    app_state=app_state,
                    message=message,
                    blocked_until=effective_blocked_until,
                    error_details="NFSE_RATE_LIMITED",
                    blocked_reason=block_reason,
                    last_nsu=latest_nsu_state.last_nsu if latest_nsu_state else None,
                    next_nsu=latest_nsu_state.next_nsu if latest_nsu_state else None,
                    documents_read=0,
                    documents_found=0,
                    batches_processed=0,
                    batch_date_min=latest_nsu_state.last_batch_min_date if latest_nsu_state else None,
                    batch_date_max=latest_nsu_state.last_batch_max_date if latest_nsu_state else None,
                    summary_lines=self._build_block_summary_lines(
                        blocked_until=effective_blocked_until,
                        nsu_state=latest_nsu_state,
                        batches_processed=0,
                        documents_read=0,
                        progress_state=latest_progress_state,
                    ),
                    seconds_remaining=(
                        rate_limit_state.remaining_seconds()
                        if rate_limit_state is not None
                        else self._seconds_until(effective_blocked_until)
                    ),
                    progress_state=latest_progress_state,
                )

            acquired, lock_record = self.lock_service.acquire(
                query_type=normalized.query_type,
                date_from=date_from,
                date_to=date_to,
            )
            if not acquired:
                return self._busy_response(self._build_lock_message(lock_record))
            network_lock = lock_record

            start_nsu, start_nsu_source, latest_nsu_state = await self._resolve_search_start_nsu(
                normalized.query_type,
                date_from=date_from,
            )
            sync_log.requested_nsu = f"{start_nsu:015d}"
            sync_log.filters_json = json.dumps(
                {
                    "tipo": normalized.query_type,
                    "data_inicial": date_from.isoformat(),
                    "data_final": date_to.isoformat(),
                    "baixar_xml": normalized.download_xml,
                    "baixar_pdf": normalized.download_pdf,
                    "termo_busca": normalized.search_text,
                    "start_nsu": start_nsu,
                    "start_nsu_source": start_nsu_source,
                },
                ensure_ascii=True,
                sort_keys=True,
            )
            sync_log.state_before = json.dumps(
                {
                    "last_nsu": latest_nsu_state.last_nsu if latest_nsu_state else None,
                    "next_nsu": latest_nsu_state.next_nsu if latest_nsu_state else None,
                    "start_nsu": start_nsu,
                    "source": start_nsu_source,
                },
                ensure_ascii=True,
                sort_keys=True,
            )
            self.db.add(sync_log)
            self.db.commit()

            if start_nsu_source == "base_nsu_env":
                logger.warning("ATENCAO: usando NFSE_BASE_NSU do .env como ponto de partida manual.")

            logger.info(
                "Fluxo NFS-e sob demanda iniciado. modo=%s tipo=%s periodo=%s..%s xml=%s pdf=%s start_nsu=%s origem_start_nsu=%s destino=%s",
                settings.runtime_mode(),
                normalized.query_type,
                date_from,
                date_to,
                normalized.download_xml,
                normalized.download_pdf,
                start_nsu,
                start_nsu_source,
                self.storage_service.get_root_path(),
            )
            logger.info("NSU inicial: %s (origem=%s)", start_nsu, start_nsu_source)

            def persist_progress(progress: NfseBatchProgress) -> None:
                nonlocal latest_progress, latest_nsu_state, latest_progress_state
                latest_progress = progress
                latest_nsu_state = self.state_service.save_last_nsu(
                    company_cnpj=settings.company_cnpj,
                    query_type=normalized.query_type,
                    environment=settings.sefaz_env,
                    last_nsu=progress.last_nsu,
                    next_nsu=progress.next_nsu,
                    last_batch_docs=progress.batch_documents,
                    last_batch_min_date=progress.batch_date_min,
                    last_batch_max_date=progress.batch_date_max,
                    batches_processed=progress.batch_number,
                    documents_read=progress.documents_read,
                    documents_in_period=progress.documents_in_period,
                    stop_reason="batch_processed",
                    rate_limited=False,
                )
                progress_status = self._infer_progress_status(
                    desired_start=date_from,
                    desired_end=date_to,
                    last_interval_start=progress.batch_date_min,
                    last_interval_end=progress.batch_date_max,
                    docs_in_period=progress.documents_in_period,
                    api_documents_found=progress.batch_documents > 0,
                )
                latest_progress_state = self.state_service.save_sync_progress(
                    company_cnpj=settings.company_cnpj,
                    query_type=normalized.query_type,
                    environment=settings.sefaz_env,
                    desired_period_start=date_from,
                    desired_period_end=date_to,
                    last_interval_start=progress.batch_date_min,
                    last_interval_end=progress.batch_date_max,
                    next_nsu=progress.next_nsu,
                    status=progress_status,
                )

            try:
                fetch_result = await self.client.list_documents(
                    query_type=normalized.query_type,
                    date_from=date_from,
                    date_to=date_to,
                    search_text=normalized.search_text,
                    start_nsu=start_nsu,
                    max_batches=max_batches,
                    progress_callback=persist_progress if not self.client.use_mock else None,
                )
            except NfseConfigurationError as exc:
                self._update_app_state_error(app_state, "NFSE_ENDPOINT_NOT_CONFIGURED", str(exc))
                return self._finish_with_error(
                    sync_log,
                    app_state=app_state,
                    message="O endpoint oficial da NFS-e nao esta configurado corretamente.",
                    error_details=str(exc),
                )
            except NfseAuthenticationError as exc:
                error_code, user_message = self._classify_authentication_error(str(exc))
                self._update_app_state_error(app_state, error_code, str(exc))
                return self._finish_with_error(
                    sync_log,
                    app_state=app_state,
                    message=user_message,
                    error_details=str(exc),
                )
            except NfseRateLimitError as exc:
                message = self._build_rate_limit_message(exc.blocked_until)
                self.state_service.save_rate_limit(
                    company_cnpj=settings.company_cnpj,
                    environment=settings.sefaz_env,
                    blocked_until=exc.blocked_until,
                    reason="HTTP 429 - limite temporario da API oficial NFS-e",
                    last_status=429,
                    endpoint=exc.endpoint,
                    retry_after_seconds=exc.retry_after_seconds,
                )
                if latest_nsu_state is not None:
                    latest_nsu_state = self.state_service.save_last_nsu(
                        company_cnpj=settings.company_cnpj,
                        query_type=normalized.query_type,
                        environment=settings.sefaz_env,
                        last_nsu=latest_nsu_state.last_nsu,
                        next_nsu=latest_nsu_state.next_nsu,
                        last_batch_docs=latest_nsu_state.last_batch_docs,
                        last_batch_min_date=latest_nsu_state.last_batch_min_date,
                        last_batch_max_date=latest_nsu_state.last_batch_max_date,
                        batches_processed=latest_nsu_state.batches_processed,
                        documents_read=latest_nsu_state.documents_read,
                        documents_in_period=latest_nsu_state.documents_in_period,
                        stop_reason="rate_limited",
                        rate_limited=True,
                    )
                latest_progress_state = self.state_service.save_sync_progress(
                    company_cnpj=settings.company_cnpj,
                    query_type=normalized.query_type,
                    environment=settings.sefaz_env,
                    desired_period_start=date_from,
                    desired_period_end=date_to,
                    last_interval_start=latest_nsu_state.last_batch_min_date if latest_nsu_state else None,
                    last_interval_end=latest_nsu_state.last_batch_max_date if latest_nsu_state else None,
                    next_nsu=latest_nsu_state.next_nsu if latest_nsu_state else start_nsu,
                    status="bloqueado_rate_limit",
                )
                self._update_app_state_rate_limited(app_state, blocked_until=exc.blocked_until, message=message)
                return self._finish_with_block(
                    sync_log,
                    app_state=app_state,
                    message=message,
                    blocked_until=exc.blocked_until,
                    error_details="NFSE_RATE_LIMITED",
                    blocked_reason="HTTP 429 - limite temporario da API oficial NFS-e",
                    last_nsu=latest_nsu_state.last_nsu if latest_nsu_state else None,
                    next_nsu=latest_nsu_state.next_nsu if latest_nsu_state else start_nsu,
                    documents_read=latest_nsu_state.documents_read if latest_nsu_state else 0,
                    documents_found=latest_nsu_state.documents_in_period if latest_nsu_state else 0,
                    batches_processed=latest_nsu_state.batches_processed if latest_nsu_state else 0,
                    batch_date_min=latest_nsu_state.last_batch_min_date if latest_nsu_state else None,
                    batch_date_max=latest_nsu_state.last_batch_max_date if latest_nsu_state else None,
                    summary_lines=self._build_block_summary_lines(
                        blocked_until=exc.blocked_until,
                        nsu_state=latest_nsu_state,
                        batches_processed=latest_nsu_state.batches_processed if latest_nsu_state else 0,
                        documents_read=latest_nsu_state.documents_read if latest_nsu_state else 0,
                        progress_state=latest_progress_state,
                    ),
                    seconds_remaining=self._seconds_until(exc.blocked_until),
                    progress_state=latest_progress_state,
                )
            except NfseClientError as exc:
                self._update_app_state_error(app_state, "NFSE_CLIENT_ERROR", str(exc))
                return self._finish_with_error(
                    sync_log,
                    app_state=app_state,
                    message="Nao foi possivel consultar o servico oficial da NFS-e.",
                    error_details=str(exc),
                )
            except Exception as exc:
                self._update_app_state_error(app_state, "NFSE_UNEXPECTED_ERROR", str(exc))
                return self._finish_with_error(
                    sync_log,
                    app_state=app_state,
                    message="Ocorreu um erro inesperado durante o download de NFS-e.",
                    error_details=str(exc),
                )

            stats = await self._persist_documents(fetch_result.documents, normalized)
            safe_next_nsu = self._next_nsu_from_fetch_result(fetch_result)
            if not self.client.use_mock:
                latest_nsu_state = self.state_service.save_last_nsu(
                    company_cnpj=settings.company_cnpj,
                    query_type=normalized.query_type,
                    environment=settings.sefaz_env,
                    last_nsu=fetch_result.last_nsu,
                    next_nsu=safe_next_nsu,
                    last_batch_docs=latest_progress.batch_documents if latest_progress else 0,
                    last_batch_min_date=latest_progress.batch_date_min if latest_progress else fetch_result.batch_date_min,
                    last_batch_max_date=latest_progress.batch_date_max if latest_progress else fetch_result.batch_date_max,
                    batches_processed=fetch_result.batches_processed,
                    documents_read=fetch_result.documents_read,
                    documents_in_period=fetch_result.docs_in_period,
                    stop_reason=fetch_result.stop_reason,
                    rate_limited=False,
                )
                self.state_service.clear_rate_limit(
                    company_cnpj=settings.company_cnpj,
                    environment=settings.sefaz_env,
                )
                latest_progress_state = self.state_service.save_sync_progress(
                    company_cnpj=settings.company_cnpj,
                    query_type=normalized.query_type,
                    environment=settings.sefaz_env,
                    desired_period_start=date_from,
                    desired_period_end=date_to,
                    last_interval_start=fetch_result.overall_date_min,
                    last_interval_end=fetch_result.overall_date_max,
                    next_nsu=safe_next_nsu,
                    status=self._infer_progress_status(
                        desired_start=date_from,
                        desired_end=date_to,
                        last_interval_start=fetch_result.overall_date_min,
                        last_interval_end=fetch_result.overall_date_max,
                        docs_in_period=fetch_result.docs_in_period,
                        api_documents_found=fetch_result.api_documents_found,
                    ),
                )

            final_state = self._resolve_final_sync_state(
                fetch_result=fetch_result,
                stats=stats,
                progress_state=latest_progress_state,
            )
            summary_lines = self._build_summary_lines(
                fetch_result=fetch_result,
                stats=stats,
                query_type=normalized.query_type,
                date_from=date_from,
                date_to=date_to,
                progress_state=latest_progress_state,
            )
            message = self._build_user_message(
                fetch_result=fetch_result,
                stats=stats,
                start_nsu=start_nsu,
                date_from=date_from,
                date_to=date_to,
                progress_state=latest_progress_state,
            )

            sync_log.finished_at = db_now()
            sync_log.status = "sucesso" if stats.documents_failed == 0 else "erro"
            sync_log.message = message
            sync_log.documents_found = fetch_result.docs_in_period
            sync_log.documents_saved = stats.documents_saved
            sync_log.documents_seen = fetch_result.documents_read
            sync_log.error_details = "\n".join(stats.warnings) if stats.warnings else None
            sync_log.response_ult_nsu = str(fetch_result.last_nsu)
            sync_log.response_max_nsu = str(fetch_result.last_nsu)
            sync_log.sync_state = final_state
            sync_log.state_after = json.dumps(
                {
                    "last_nsu": fetch_result.last_nsu,
                    "next_nsu": safe_next_nsu,
                    "stop_reason": fetch_result.stop_reason,
                },
                ensure_ascii=True,
                sort_keys=True,
            )
            self.db.add(sync_log)

            self._update_app_state_success(
                app_state,
                last_nsu=fetch_result.last_nsu,
                message=message,
                final_state=final_state,
            )
            self.db.commit()

            logger.info(
                "NFS-e finalizado | tipo=%s | lotes=%s | docs_lidos=%s | docs_periodo=%s | xml=%s | pdf=%s | "
                "pdf_fallback=%s | pdf_rate_limited=%s | existentes=%s | fora_periodo=%s | last_nsu=%s | pdf_strategy=%s",
                normalized.query_type,
                fetch_result.batches_processed,
                fetch_result.documents_read,
                fetch_result.docs_in_period,
                stats.xml_saved,
                stats.pdf_saved,
                stats.pdf_fallback_saved,
                stats.pdf_rate_limited,
                stats.existing_files,
                fetch_result.documents_outside_period,
                fetch_result.last_nsu,
                stats.pdf_strategy_summary,
            )
            logger.info(
                "[NFS-e CONCLUIDO] batches=%s | docs_lidos=%s | docs_periodo=%s | xml_salvos=%s | pdf_salvos=%s | "
                "pdf_rate_limited=%s | pdf_strategy=%s | ignorados=%s | erros=%s | nsu_final=%s | destino=%s | usuario=%s",
                fetch_result.batches_processed,
                fetch_result.documents_read,
                fetch_result.docs_in_period,
                stats.xml_saved,
                stats.pdf_saved,
                stats.pdf_rate_limited,
                stats.pdf_strategy_summary,
                stats.existing_files,
                stats.documents_failed,
                safe_next_nsu,
                self.storage_service.get_root_path(),
                get_runtime_identity(),
            )

            return SyncResponse(
                success=stats.documents_failed == 0,
                message=message,
                documents_found=fetch_result.docs_in_period,
                documents_saved=stats.documents_saved,
                documents_failed=stats.documents_failed,
                documents_skipped=stats.existing_files,
                xml_saved=stats.xml_saved,
                pdf_saved=stats.pdf_saved,
                pdf_fallback_saved=stats.pdf_fallback_saved,
                documents_read=fetch_result.documents_read,
                docs_in_period=fetch_result.docs_in_period,
                documents_outside_period=fetch_result.documents_outside_period,
                storage_path=str(self.storage_service.get_root_path()),
                saved_locations=self._collect_saved_locations(stats.saved_paths),
                caminho_xml=str(stats.xml_paths[0]) if stats.xml_paths else None,
                caminho_pdf=str(stats.pdf_paths[0]) if stats.pdf_paths else None,
                caminhos_xml=[str(path) for path in stats.xml_paths[:10]],
                caminhos_pdf=[str(path) for path in stats.pdf_paths[:10]],
                warnings=stats.warnings,
                batches_processed=fetch_result.batches_processed,
                last_nsu=str(fetch_result.last_nsu),
                next_nsu=str(safe_next_nsu),
                integration_status=fetch_result.integration_status,
                pdf_strategy=stats.pdf_strategy_summary,
                sync_state=final_state,
                stop_reason=fetch_result.stop_reason,
                query_type=normalized.query_type,
                period_from=date_from.isoformat(),
                period_to=date_to.isoformat(),
                batch_date_min=fetch_result.overall_date_min.isoformat() if fetch_result.overall_date_min else None,
                batch_date_max=fetch_result.overall_date_max.isoformat() if fetch_result.overall_date_max else None,
                progress_status=latest_progress_state.status if latest_progress_state else None,
                progress_message=self._progress_status_message(latest_progress_state) if latest_progress_state else None,
                summary_lines=summary_lines,
            )
        finally:
            if network_lock is not None:
                self.lock_service.release(network_lock.token)
            NFSE_SYNC_GUARD.release()

    def client_summary(self) -> dict[str, str]:
        """Expose UI-friendly integration information."""
        return {
            "service_label": self.client.service_label,
            "docs_url": self.client.docs_url,
            "api_base_url": self.client.api_base_url,
        }

    def ui_runtime_snapshot(self) -> dict[str, object]:
        """Expose runtime guardrails for the home page without remote calls."""
        rate_limit_state = self.state_service.get_rate_limit(
            company_cnpj=settings.company_cnpj,
            environment=settings.sefaz_env,
        )
        progress_state = self.state_service.get_sync_progress(
            company_cnpj=settings.company_cnpj,
            query_type="recebidas",
            environment=settings.sefaz_env,
        )
        nsu_state = self.state_service.get_nsu_state(
            company_cnpj=settings.company_cnpj,
            query_type="recebidas",
            environment=settings.sefaz_env,
        )
        app_state = self._get_or_create_app_state()
        db_blocked_until = self._get_active_rate_limit_block_until(app_state)
        lock_record = self.lock_service.read_active_lock()
        active_message = self._build_rate_limit_message(rate_limit_state.blocked_until) if rate_limit_state else None
        if not active_message and db_blocked_until is not None:
            active_message = self._build_rate_limit_message(db_blocked_until)
        if not active_message and lock_record is not None:
            active_message = self._build_lock_message(lock_record)
        return {
            "rate_limit_active": rate_limit_state is not None or db_blocked_until is not None,
            "rate_limit_until": rate_limit_state.blocked_until if rate_limit_state else db_blocked_until,
            "rate_limit_message": active_message,
            "query_in_progress": lock_record is not None or NFSE_SYNC_GUARD.locked(),
            "download_disabled": (
                rate_limit_state is not None or db_blocked_until is not None or lock_record is not None or NFSE_SYNC_GUARD.locked()
            ),
            "lock_owner": f"{lock_record.user}@{lock_record.machine}" if lock_record is not None else None,
            "lock_message": self._build_lock_message(lock_record) if lock_record is not None else None,
            "progress_status": progress_state.status if progress_state else None,
            "progress_message": (
                self._progress_status_message(progress_state)
                if progress_state
                else "Selecione o periodo e clique em Consultar e baixar. O app baixa apenas as NFS-e filtradas."
            ),
            "progress_next_nsu": progress_state.next_nsu if progress_state else (nsu_state.next_nsu if nsu_state else None),
            "progress_last_interval_start": progress_state.last_interval_start if progress_state else None,
            "progress_last_interval_end": progress_state.last_interval_end if progress_state else None,
        }

    def reset_nsu_state(self, payload: NsuResetRequest) -> NsuResetResponse:
        """Explicitly reset the persisted incremental state for one NFS-e type."""
        query_type = normalize_nfse_query_type(payload.query_type)
        target_nsu = max(0, int(str(payload.target_nsu or "0").strip() or "0"))
        self.state_service.reset_last_nsu(
            company_cnpj=settings.company_cnpj,
            query_type=query_type,
            environment=settings.sefaz_env,
            target_nsu=target_nsu,
        )
        self.state_service.save_sync_progress(
            company_cnpj=settings.company_cnpj,
            query_type=query_type,
            environment=settings.sefaz_env,
            desired_period_start=None,
            desired_period_end=None,
            last_interval_start=None,
            last_interval_end=None,
            next_nsu=target_nsu,
            status="reset_manual",
        )
        return NsuResetResponse(
            success=True,
            message=f"NSU reiniciado manualmente para {query_type}. A proxima consulta comecara em {target_nsu}.",
            current_nsu=f"{target_nsu:015d}",
            max_nsu=f"{target_nsu:015d}",
            sync_state="NFSE_ADMIN_RESET",
        )

    async def _persist_documents(self, documents: list[NfseRemoteDocument], filters: SyncRequest) -> PersistStats:
        stats = PersistStats()
        for document in documents:
            await self._persist_raw_cache(document, stats)
            if document.query_type not in {"recebidas", "emitidas"}:
                stats.warnings.append(
                    f"NSU {document.nsu or document.document_id} salvo apenas em cache: classificacao indefinida."
                )
                continue
            if filters.download_xml:
                await self._persist_xml(document, stats)
            if filters.download_pdf:
                await self._persist_pdf(document, stats)
        return stats

    async def _persist_raw_cache(self, document: NfseRemoteDocument, stats: PersistStats) -> None:
        if not bool(getattr(settings, "nfse_save_all_received_dfes", True)):
            return
        if not document.xml_content:
            return
        try:
            outcome = self.storage_service.save_raw_xml_cache(document, document.xml_content)
        except OSError as exc:
            stats.warnings.append(f"Falha ao salvar cache tecnico do NSU {document.nsu}: {exc}")
            return
        if outcome.saved:
            logger.info("XML bruto cacheado. nsu=%s caminho=%s", document.nsu, outcome.path)

    async def _persist_xml(self, document: NfseRemoteDocument, stats: PersistStats) -> None:
        xml_content = document.xml_content
        if not xml_content and document.access_key:
            xml_content = await self.client.download_xml_by_access_key(document.access_key)

        if not xml_content:
            stats.documents_failed += 1
            stats.warnings.append(f"Falha ao obter o XML oficial da NFS-e {document.number}.")
            return

        try:
            outcome = self.storage_service.save_xml(document, xml_content)
        except ValueError as exc:
            stats.warnings.append(f"NSU {document.nsu or document.document_id} ignorado na pasta final: {exc}")
            return
        except OSError as exc:
            stats.documents_failed += 1
            stats.warnings.append(
                f"Nao foi possivel salvar em {self.storage_service.get_root_path()}. Verifique a pasta de rede. ({exc})"
            )
            return
        document.xml_file_path = str(outcome.path)
        self._apply_save_outcome(document=document, file_format="XML", outcome=outcome, stats=stats)

    async def _persist_pdf(self, document: NfseRemoteDocument, stats: PersistStats) -> None:
        try:
            resolution = await self.pdf_service.resolve_pdf(self.client, document)
        except NfseRateLimitError:
            stats.pdf_rate_limited += 1
            message = (
                f"PDF bloqueado por rate limit (429) para NSU={document.nsu}. "
                "XML foi salvo. PDF sera ignorado nesta execucao."
            )
            stats.warnings.append(message)
            logger.warning(message)
            return
        except Exception as exc:
            stats.documents_failed += 1
            stats.warnings.append(f"Erro ao gerar PDF para NSU={document.nsu}: {exc}")
            logger.error("Erro ao gerar PDF para NSU=%s: %s", document.nsu, exc, exc_info=True)
            return

        if resolution.content is None:
            logger.warning("Skipping PDF save for NSU=%s: invalid or missing content", document.nsu)
            stats.warnings.append(f"Falha ao obter o PDF da NFS-e {document.number}.")
            return

        if not isinstance(resolution.content, bytes) or not resolution.content.startswith(b"%PDF"):
            logger.warning("Skipping PDF save for NSU=%s: invalid or missing content", document.nsu)
            stats.warnings.append(f"PDF invalido para a NFS-e {document.number}.")
            return

        try:
            outcome = self.storage_service.save_pdf(document, resolution.content)
        except ValueError as exc:
            stats.documents_failed += 1
            stats.warnings.append(f"PDF rejeitado para a NFS-e {document.number}: {exc}")
            return
        except OSError as exc:
            stats.documents_failed += 1
            stats.warnings.append(
                f"Nao foi possivel salvar em {self.storage_service.get_root_path()}. Verifique a pasta de rede. ({exc})"
            )
            return
        self._apply_save_outcome(document=document, file_format="PDF", outcome=outcome, stats=stats)
        if resolution.used_fallback and outcome.saved:
            stats.pdf_fallback_saved += 1
        if outcome.saved or outcome.already_exists:
            stats.pdf_strategy_labels.add(resolution.strategy_label)
            logger.info(
                "PDF da NFS-e resolvido. numero=%s nsu=%s estrategia=%s origem=%s caminho=%s",
                document.number,
                document.nsu,
                resolution.strategy_label,
                resolution.source,
                outcome.path,
            )
        if resolution.warning:
            stats.warnings.append(resolution.warning)

    def _apply_save_outcome(
        self,
        *,
        document: NfseRemoteDocument,
        file_format: str,
        outcome: SaveOutcome,
        stats: PersistStats,
    ) -> None:
        self._ensure_document_index(document=document, file_format=file_format, path=outcome.path)

        if outcome.already_exists:
            stats.existing_files += 1
            return

        if file_format == "XML":
            stats.xml_saved += 1
            stats.xml_paths.append(outcome.path)
        else:
            stats.pdf_saved += 1
            stats.pdf_paths.append(outcome.path)
        stats.saved_paths.append(outcome.path)

    def _ensure_document_index(self, *, document: NfseRemoteDocument, file_format: str, path: Path) -> None:
        existing = self.db.query(Document).filter(Document.file_path == str(path)).first()
        if existing:
            return

        self.db.add(
            Document(
                nsu=self._build_nsu(document),
                access_key=document.access_key,
                schema_name="nfse_v1",
                document_type=document.document_type,
                document_family="NFSE",
                file_format=file_format,
                issuer_cnpj=document.issuer_cnpj,
                issuer_name=document.issuer_name,
                recipient_cnpj=document.recipient_cnpj,
                recipient_name=document.recipient_name,
                issue_date=document.issue_date,
                file_path=str(path),
                file_name=path.name,
                status=document.status,
                raw_xml_type="NFS-e",
            )
        )

    def _normalize_filters(self, filters: SyncRequest) -> SyncRequest:
        filters.query_type = normalize_nfse_query_type(filters.query_type)
        if filters.search_text:
            filters.search_text = filters.search_text.strip() or None
        return filters

    def _resolve_period(self, filters: SyncRequest) -> tuple[date, date]:
        if filters.date_from and filters.date_to:
            return filters.date_from, filters.date_to
        end_date = filters.date_to or db_now().date()
        start_date = filters.date_from or (end_date - timedelta(days=self.DEFAULT_LOOKBACK_DAYS - 1))
        return start_date, end_date

    def _validate_request(self, filters: SyncRequest, *, date_from: date, date_to: date) -> SyncResponse | None:
        if not filters.download_xml and not filters.download_pdf:
            return SyncResponse(
                success=False,
                message="Selecione pelo menos XML ou PDF antes de iniciar o download.",
                documents_found=0,
                documents_saved=0,
                error_details="DOWNLOAD_FORMAT_REQUIRED",
                storage_path=str(self.storage_service.get_root_path()),
            )

        if date_from > date_to:
            return SyncResponse(
                success=False,
                message="A data inicial nao pode ser maior que a data final.",
                documents_found=0,
                documents_saved=0,
                error_details="INVALID_DATE_RANGE",
                storage_path=str(self.storage_service.get_root_path()),
            )

        period_days = (date_to - date_from).days + 1
        if period_days > MAX_NFSE_PERIOD_DAYS:
            return SyncResponse(
                success=False,
                message="O periodo informado nao pode ser superior a 30 dias.",
                documents_found=0,
                documents_saved=0,
                error_details="NFSE_PERIOD_TOO_LARGE",
                storage_path=str(self.storage_service.get_root_path()),
            )

        return None

    def _create_sync_log(self, filters: SyncRequest, *, date_from: date, date_to: date) -> SyncLog:
        sync_log = SyncLog(
            started_at=db_now(),
            mode=settings.runtime_mode(),
            company_cnpj=settings.company_cnpj or None,
            sefaz_env=settings.sefaz_env,
            status="em_progresso",
            message="Consulta de NFS-e iniciada",
            sync_state="NFSE_RUNNING",
            endpoint=self.client.service_label,
            filters_json=json.dumps(
                {
                    "tipo": filters.query_type,
                    "data_inicial": date_from.isoformat(),
                    "data_final": date_to.isoformat(),
                    "baixar_xml": filters.download_xml,
                    "baixar_pdf": filters.download_pdf,
                    "termo_busca": filters.search_text,
                },
                ensure_ascii=True,
                sort_keys=True,
            ),
        )
        self.db.add(sync_log)
        self.db.commit()
        self.db.refresh(sync_log)
        return sync_log

    def _finish_with_error(
        self,
        sync_log: SyncLog,
        *,
        app_state: AppState,
        message: str,
        error_details: str,
    ) -> SyncResponse:
        sync_log.finished_at = db_now()
        sync_log.status = "erro"
        sync_log.message = message
        sync_log.error_details = error_details
        sync_log.sync_state = "NFSE_ERROR"
        self.db.add(sync_log)
        self.db.add(app_state)
        self.db.commit()
        return SyncResponse(
            success=False,
            message=message,
            documents_found=0,
            documents_saved=0,
            error_details=error_details,
            storage_path=str(self.storage_service.get_root_path()),
            alert_level="error",
            sync_state="NFSE_ERROR",
        )

    def _finish_with_block(
        self,
        sync_log: SyncLog,
        *,
        app_state: AppState,
        message: str,
        blocked_until: datetime | None,
        error_details: str,
        blocked_reason: str | None = None,
        last_nsu: int | None = None,
        next_nsu: int | None = None,
        documents_read: int = 0,
        documents_found: int = 0,
        batches_processed: int = 0,
        batch_date_min: datetime | None = None,
        batch_date_max: datetime | None = None,
        summary_lines: list[str] | None = None,
        seconds_remaining: int | None = None,
        progress_state: SyncProgressState | None = None,
    ) -> SyncResponse:
        sync_log.finished_at = db_now()
        sync_log.status = "bloqueado"
        sync_log.message = message
        sync_log.error_details = error_details
        sync_log.sync_state = "NFSE_RATE_LIMITED"
        sync_log.documents_found = documents_found
        sync_log.documents_seen = documents_read
        sync_log.response_ult_nsu = self._format_nsu(last_nsu)
        sync_log.response_max_nsu = self._format_nsu(last_nsu)
        sync_log.state_after = json.dumps(
            {
                "blocked_until": blocked_until.isoformat() if blocked_until else None,
                "last_nsu": last_nsu,
                "next_nsu": next_nsu,
                "batches_processed": batches_processed,
            },
            ensure_ascii=True,
            sort_keys=True,
        )
        self.db.add(sync_log)
        self.db.add(app_state)
        self.db.commit()
        return SyncResponse(
            success=False,
            message=message,
            documents_found=documents_found,
            documents_saved=0,
            error_details=error_details,
            blocked_until=blocked_until,
            blocked_reason=blocked_reason,
            seconds_remaining=seconds_remaining,
            storage_path=str(self.storage_service.get_root_path()),
            alert_level="warning",
            sync_state="NFSE_RATE_LIMITED",
            batches_processed=batches_processed,
            documents_read=documents_read,
            last_nsu=self._format_nsu(last_nsu),
            next_nsu=self._format_nsu(next_nsu),
            batch_date_min=batch_date_min.isoformat() if batch_date_min else None,
            batch_date_max=batch_date_max.isoformat() if batch_date_max else None,
            progress_status=progress_state.status if progress_state else None,
            progress_message=self._progress_status_message(progress_state) if progress_state else None,
            summary_lines=summary_lines or [],
        )

    def _busy_response(self, message: str) -> SyncResponse:
        return SyncResponse(
            success=False,
            message=message,
            documents_found=0,
            documents_saved=0,
            error_details="NFSE_QUERY_ALREADY_RUNNING",
            storage_path=str(self.storage_service.get_root_path()),
            alert_level="warning",
            sync_state="NFSE_RUNNING",
        )

    @staticmethod
    def _classify_authentication_error(error_details: str) -> tuple[str, str]:
        normalized = error_details.lower()
        if "certificado" in normalized:
            return (
                "NFSE_CERTIFICATE_ERROR",
                "Certificado digital invalido ou expirado. Verifique o arquivo e a senha.",
            )
        return "NFSE_AUTH_ERROR", "Acesso negado pelo servico oficial. Verifique o certificado e o CNPJ."

    @staticmethod
    def _build_rate_limit_message(blocked_until: datetime) -> str:
        return (
            "O servico oficial da NFS-e atingiu o limite temporario de consultas. "
            f"Aguarde ate {format_block_until(blocked_until)} para tentar novamente."
        )

    @staticmethod
    def _build_lock_message(lock_record: LockRecord) -> str:
        return (
            f"{LOCK_BUSY_MESSAGE} "
            f"Usuario: {lock_record.user} | Maquina: {lock_record.machine} | "
            f"Inicio: {format_block_until(lock_record.started_at)} | "
            f"Tipo: {lock_record.query_type} | Periodo: {lock_record.date_from:%d/%m/%Y} a {lock_record.date_to:%d/%m/%Y}."
        )

    @staticmethod
    def _build_nsu(document: NfseRemoteDocument) -> str:
        if document.nsu is not None:
            return f"{int(document.nsu):015d}"
        source = "".join(char for char in (document.access_key or document.document_id) if char.isdigit())
        if not source:
            source = "1"
        return source[-15:].zfill(15)

    def _build_summary_lines(
        self,
        *,
        fetch_result: NfseFetchResult,
        stats: PersistStats,
        query_type: str,
        date_from: date,
        date_to: date,
        progress_state: SyncProgressState | None,
    ) -> list[str]:
        if progress_state and progress_state.status == "ainda_nao_alcancou_periodo":
            status_label = "consulta ainda nao alcancou o periodo"
        elif progress_state and progress_state.status == "periodo_ultrapassado_sem_match":
            status_label = "periodo ultrapassado sem notas compativeis"
        elif fetch_result.docs_in_period == 0 and fetch_result.api_documents_found:
            status_label = "nenhum documento dentro do periodo"
        elif stats.documents_failed == 0:
            status_label = "concluido"
        else:
            status_label = "concluido com falhas"

        next_nsu = self._next_nsu_from_fetch_result(fetch_result)
        summary = [
            f"Status: {status_label}",
            f"Tipo: {query_type.upper()}",
            f"Periodo solicitado: {date_from:%d/%m/%Y} a {date_to:%d/%m/%Y}",
            f"Encontradas: {fetch_result.docs_in_period}",
            f"XML salvos: {stats.xml_saved}",
            f"PDF salvos: {stats.pdf_saved}",
            f"PDF bloqueados por rate limit: {stats.pdf_rate_limited}",
            f"Ignoradas: {stats.existing_files}",
            f"Erros: {stats.documents_failed}",
            f"Lotes percorridos: {fetch_result.batches_processed}",
            f"Documentos lidos: {fetch_result.documents_read}",
            f"Ignorados fora do periodo: {fetch_result.documents_outside_period}",
            f"NSU atual: {next_nsu}",
            f"Estrategia de PDF: {stats.pdf_strategy_summary}",
            f"Motivo da parada: {self._translate_stop_reason(fetch_result.stop_reason)}",
        ]

        if fetch_result.overall_date_min or fetch_result.overall_date_max:
            min_label = fetch_result.overall_date_min.strftime("%d/%m/%Y") if fetch_result.overall_date_min else "---"
            max_label = fetch_result.overall_date_max.strftime("%d/%m/%Y") if fetch_result.overall_date_max else "---"
            summary.append(f"Periodo dos documentos processados: {min_label} a {max_label}")
        if progress_state:
            summary.append(f"Progresso da consulta: {self._progress_status_message(progress_state)}")
        if stats.xml_paths:
            summary.append(f"XML salvo em: {stats.xml_paths[0]}")
        if stats.pdf_paths:
            summary.append(f"PDF salvo em: {stats.pdf_paths[0]}")
        return summary

    def _build_block_summary_lines(
        self,
        *,
        blocked_until: datetime | None,
        nsu_state: NsuState | None,
        batches_processed: int | None = None,
        documents_read: int | None = None,
        progress_state: SyncProgressState | None = None,
    ) -> list[str]:
        summary = [
            "Status: bloqueado temporariamente pela API oficial",
            f"Lotes consultados nesta execucao: {batches_processed if batches_processed is not None else (nsu_state.batches_processed if nsu_state else 0)}",
            f"Documentos lidos: {documents_read if documents_read is not None else (nsu_state.documents_read if nsu_state else 0)}",
            f"Ultimo NSU salvo: {nsu_state.last_nsu if nsu_state else 0}",
            f"Proximo NSU: {nsu_state.next_nsu if nsu_state else 0}",
        ]
        if nsu_state and (nsu_state.last_batch_min_date or nsu_state.last_batch_max_date):
            min_label = (
                nsu_state.last_batch_min_date.strftime("%d/%m/%Y")
                if nsu_state.last_batch_min_date
                else "---"
            )
            max_label = (
                nsu_state.last_batch_max_date.strftime("%d/%m/%Y")
                if nsu_state.last_batch_max_date
                else "---"
            )
            summary.append(f"Intervalo real do ultimo lote: {min_label} ate {max_label}")
        if blocked_until is not None:
            summary.append(f"Bloqueado ate: {blocked_until:%H:%M}")
            summary.append("Nenhuma nova chamada sera feita ate esse horario")
        if progress_state:
            summary.append(f"Progresso da consulta: {self._progress_status_message(progress_state)}")
        return summary

    def _build_user_message(
        self,
        *,
        fetch_result: NfseFetchResult,
        stats: PersistStats,
        start_nsu: int,
        date_from: date,
        date_to: date,
        progress_state: SyncProgressState | None,
    ) -> str:
        progress_message = self._progress_status_message(progress_state)

        if not fetch_result.api_documents_found:
            return (
                "Nenhuma NFS-e encontrada no periodo informado nos lotes processados. "
                f"NSU atual: {self._next_nsu_from_fetch_result(fetch_result)}."
            )

        if fetch_result.docs_in_period == 0:
            data_min = fetch_result.overall_date_min.strftime("%d/%m/%Y") if fetch_result.overall_date_min else "---"
            data_max = fetch_result.overall_date_max.strftime("%d/%m/%Y") if fetch_result.overall_date_max else "---"
            nsu_atual = self._next_nsu_from_fetch_result(fetch_result)
            if progress_state and progress_state.status == "ainda_nao_alcancou_periodo":
                return (
                    f"Nenhuma NFS-e encontrada no periodo {date_from:%d/%m/%Y} a {date_to:%d/%m/%Y} nos lotes processados. "
                    "A consulta da API ainda esta em documentos antigos. "
                    f"Periodo dos documentos processados: {data_min} a {data_max}. "
                    f"NSU atual: {nsu_atual}. Tente ampliar o periodo ou executar uma nova consulta mais ampla. "
                    f"{progress_message}"
                )
            if progress_state and progress_state.status == "periodo_ultrapassado_sem_match":
                return (
                    f"Nenhuma NFS-e encontrada no periodo {date_from:%d/%m/%Y} a {date_to:%d/%m/%Y} nos lotes processados. "
                    f"Periodo dos documentos processados: {data_min} a {data_max}. "
                    f"NSU atual: {nsu_atual}. Tente ampliar o periodo ou executar uma nova consulta."
                )
            return (
                "A API retornou documentos, mas nenhum deles pertencia ao periodo filtrado nos lotes processados. "
                f"Nenhuma NFS-e encontrada no periodo {date_from:%d/%m/%Y} a {date_to:%d/%m/%Y} nos lotes processados. "
                f"Periodo dos documentos processados: {data_min} a {data_max}. "
                f"NSU atual: {nsu_atual}. O app percorreu {fetch_result.batches_processed} lote(s) a partir do NSU {start_nsu}."
            )

        if fetch_result.docs_in_period == 1 and (stats.xml_paths or stats.pdf_paths):
            lines: list[str] = []
            if stats.xml_paths:
                lines.append(f"XML salvo em: {stats.xml_paths[0]}")
            if stats.pdf_paths:
                suffix = " (fallback local)" if stats.pdf_fallback_saved else ""
                lines.append(f"PDF salvo em: {stats.pdf_paths[0]}{suffix}")
            if lines:
                return "\n".join(lines)

        if stats.documents_saved > 1 and stats.documents_failed == 0:
            branch = "RECEBIDAS" if fetch_result.documents and fetch_result.documents[0].query_type == "recebidas" else "EMITIDAS"
            return (
                f"{fetch_result.docs_in_period} NFS-e baixadas com sucesso. "
                f"Arquivos em: {self.storage_service.get_root_path() / branch}"
            )

        if stats.documents_saved > 0 and stats.documents_failed > 0:
            return (
                f"{stats.documents_saved} arquivos salvos com sucesso. "
                f"{stats.documents_failed} falharam. Veja o log para detalhes."
            )

        if stats.documents_saved == 0 and stats.documents_failed > 0:
            return "Nenhum arquivo foi salvo com sucesso nesta execucao. Veja o log para detalhes."

        if stats.existing_files and stats.documents_saved == 0 and stats.documents_failed == 0:
            return "Os arquivos selecionados ja estavam salvos no caminho de rede configurado."

        return "Consulta de NFS-e concluida."

    @staticmethod
    def _translate_stop_reason(stop_reason: str | None) -> str:
        mapping = {
            "mock_catalog_filtered": "catalogo mock filtrado",
            "api_no_documents": "API sem documentos disponiveis",
            "first_match_found": "primeira nota compativel encontrada",
            "matching_documents_found": "notas compativeis encontradas",
            "max_docs_reached": "limite de documentos por execucao atingido",
            "max_empty_filter_batches_reached": "limite de lotes vazios apos filtro atingido",
            "period_surpassed": "lotes ja passaram do periodo solicitado",
            "docs_outside_period": "documentos retornados apenas fora do periodo",
            "max_batches_reached": "limite de lotes configurado atingido",
            "rate_limited": "limite temporario de consultas",
        }
        return mapping.get(stop_reason or "", stop_reason or "nao informado")

    @staticmethod
    def _resolve_final_sync_state(
        *,
        fetch_result: NfseFetchResult,
        stats: PersistStats,
        progress_state: SyncProgressState | None = None,
    ) -> str:
        if not fetch_result.api_documents_found:
            return "NFSE_API_NO_DOCUMENTS"
        if progress_state and progress_state.status == "ainda_nao_alcancou_periodo":
            return "NFSE_PROGRESS_PENDING_PERIOD"
        if progress_state and progress_state.status == "periodo_ultrapassado_sem_match":
            return "NFSE_PERIOD_SURPASSED_NO_MATCH"
        if fetch_result.api_documents_found and fetch_result.docs_in_period == 0:
            return "NFSE_DOCS_OUTSIDE_PERIOD"
        if stats.documents_failed > 0 and stats.documents_saved == 0:
            return "NFSE_TOTAL_FAILURE"
        if stats.documents_failed > 0 and stats.documents_saved > 0:
            return "NFSE_PARTIAL_FAILURE"
        if stats.existing_files > 0 and stats.documents_saved == 0:
            return "NFSE_ALREADY_EXISTING"
        if stats.pdf_fallback_saved > 0:
            return "NFSE_PDF_FALLBACK"
        if stats.pdf_saved > 0:
            return "NFSE_PDF_SAVED"
        if stats.xml_saved > 0:
            return "NFSE_XML_SAVED"
        return "NFSE_DOCUMENTS_FOUND"

    @staticmethod
    def _collect_saved_locations(saved_paths: list[Path]) -> list[str]:
        locations: list[str] = []
        for path in saved_paths:
            parent = str(path.parent)
            if parent not in locations:
                locations.append(parent)
        return locations[:5]

    def _get_or_create_app_state(self) -> AppState:
        target_cnpj = settings.company_cnpj or None
        query = self.db.query(AppState).filter(
            AppState.mode == settings.runtime_mode(),
            AppState.sefaz_env == settings.sefaz_env,
        )
        if target_cnpj:
            query = query.filter(AppState.company_cnpj == target_cnpj)

        app_state = query.order_by(AppState.id.asc()).first()
        if app_state:
            return app_state

        app_state = AppState(
            company_cnpj=target_cnpj,
            mode=settings.runtime_mode(),
            sefaz_env=settings.sefaz_env,
            last_nsu="000000000000000",
            last_max_nsu="000000000000000",
            last_nsu_consumed="000000000000000",
            last_max_nsu_seen="000000000000000",
            last_message="Fluxo NFS-e pronto para consultar e baixar.",
            state_updated_at=db_now(),
        )
        self.db.add(app_state)
        self.db.commit()
        self.db.refresh(app_state)
        return app_state

    @staticmethod
    def _get_active_rate_limit_block_until(app_state: AppState) -> datetime | None:
        if (
            app_state.local_blocked_until
            and app_state.local_blocked_until > db_now()
            and app_state.last_error_code == "NFSE_RATE_LIMITED"
        ):
            return app_state.local_blocked_until
        return None

    async def _resolve_search_start_nsu(
        self,
        query_type: str,
        *,
        date_from: date,
    ) -> tuple[int, str, NsuState | None]:
        try:
            persisted_state = self.state_service.get_nsu_state(
                company_cnpj=settings.company_cnpj,
                query_type=query_type,
                environment=settings.sefaz_env,
            )
            if self.client.use_mock:
                return self._resolve_start_nsu(query_type)

            estimated_start_nsu = await self._run_estimated_start_nsu(date_from)
        except Exception as exc:
            logger.warning("Estimativa de NSU falhou, usando origem sequencial. motivo=%s", exc, exc_info=True)
            start_nsu, start_nsu_source, fallback_state = self._resolve_start_nsu(query_type)
            return start_nsu, start_nsu_source, fallback_state

        if estimated_start_nsu is None:
            logger.warning("Estimativa de NSU indisponivel, usando origem sequencial")
            start_nsu, start_nsu_source, fallback_state = self._resolve_start_nsu(query_type)
            return start_nsu, start_nsu_source, fallback_state

        logger.info("Estimated start NSU for %s: %s", date_from, estimated_start_nsu)
        return estimated_start_nsu, "date_range_estimate", persisted_state

    async def _run_estimated_start_nsu(self, date_from: date) -> int | None:
        estimated_nsu = await self.client.get_nsu_for_date(date_from)
        return estimated_nsu or None

    def _resolve_start_nsu(self, query_type: str) -> tuple[int, str, NsuState | None]:
        persisted_state = self.state_service.get_nsu_state(
            company_cnpj=settings.company_cnpj,
            query_type=query_type,
            environment=settings.sefaz_env,
        )
        base_nsu = settings.get_nfse_base_nsu()
        if base_nsu > 0:
            logger.info("start_nsu escolhido=%s origem=base_nsu_env", base_nsu)
            return base_nsu, "base_nsu_env", persisted_state
        if persisted_state is not None:
            logger.info("start_nsu escolhido=%s origem=state", persisted_state.next_nsu)
            return persisted_state.next_nsu, "state", persisted_state
        logger.info("start_nsu escolhido=0 origem=default")
        return 0, "default", None

    @staticmethod
    def _format_nsu(value: int | None) -> str | None:
        if value is None:
            return None
        return f"{int(value):015d}"

    @staticmethod
    def _seconds_until(value: datetime | None) -> int | None:
        if value is None:
            return None
        return max(0, int((value - db_now()).total_seconds()))

    @staticmethod
    def _next_nsu_from_fetch_result(fetch_result: NfseFetchResult) -> int:
        candidate = int(fetch_result.next_nsu or 0)
        if candidate > int(fetch_result.last_nsu or 0):
            return candidate
        return int(fetch_result.last_nsu or 0) + 1

    @staticmethod
    def _infer_progress_status(
        *,
        desired_start: date,
        desired_end: date,
        last_interval_start: datetime | None,
        last_interval_end: datetime | None,
        docs_in_period: int,
        api_documents_found: bool,
    ) -> str:
        if docs_in_period > 0:
            return "periodo_alcancado_com_match"
        if not api_documents_found:
            return "sem_documentos_na_api"
        if last_interval_end and last_interval_end.date() < desired_start:
            return "ainda_nao_alcancou_periodo"
        if last_interval_start and last_interval_start.date() > desired_end:
            return "periodo_ultrapassado_sem_match"
        if last_interval_start and last_interval_end:
            if last_interval_start.date() <= desired_end and last_interval_end.date() >= desired_start:
                return "periodo_alcancado_sem_match"
        return "progresso_indefinido"

    def _progress_status_message(self, progress_state: SyncProgressState | None) -> str:
        if progress_state is None:
            return "Nenhuma consulta sob demanda executada ainda."

        interval_start = (
            progress_state.last_interval_start.strftime("%Y-%m-%d")
            if progress_state.last_interval_start
            else "---"
        )
        interval_end = (
            progress_state.last_interval_end.strftime("%Y-%m-%d")
            if progress_state.last_interval_end
            else "---"
        )
        desired_start = (
            progress_state.desired_period_start.strftime("%Y-%m-%d")
            if progress_state.desired_period_start
            else "---"
        )
        desired_end = (
            progress_state.desired_period_end.strftime("%Y-%m-%d")
            if progress_state.desired_period_end
            else "---"
        )
        next_nsu = progress_state.next_nsu

        mapping = {
            "ainda_nao_alcancou_periodo": (
                f"Ultimo lote lido: {interval_start} ate {interval_end}. "
                f"O periodo solicitado vai de {desired_start} ate {desired_end}. "
                f"A consulta sob demanda ainda nao alcancou o periodo desejado. Proximo NSU: {next_nsu}."
            ),
            "periodo_alcancado_com_match": (
                f"A consulta sob demanda alcancou o periodo solicitado e encontrou notas compativeis. Proximo NSU: {next_nsu}."
            ),
            "periodo_alcancado_sem_match": (
                f"O lote ja cruzou o periodo solicitado ({desired_start} ate {desired_end}), mas nenhuma nota compativel "
                f"foi filtrada nesse trecho. Proximo NSU: {next_nsu}."
            ),
            "periodo_ultrapassado_sem_match": (
                f"A consulta sob demanda ja passou pelo periodo solicitado. Ultimo lote lido: {interval_start} ate {interval_end}. "
                f"Proximo NSU: {next_nsu}."
            ),
            "bloqueado_rate_limit": (
                f"A consulta sob demanda avancou ate o proximo NSU {next_nsu}, mas esta bloqueada temporariamente por rate limit."
            ),
            "sem_documentos_na_api": "A API oficial nao retornou documentos nos lotes consultados.",
            "reset_manual": f"Referencia de NSU redefinida manualmente. A proxima consulta usara o NSU {next_nsu} como apoio.",
            "progresso_indefinido": f"Ultima referencia tecnica salva ate o proximo NSU {next_nsu}.",
        }
        return mapping.get(progress_state.status, mapping["progresso_indefinido"])

    def _update_app_state_success(
        self,
        app_state: AppState,
        *,
        last_nsu: int,
        message: str,
        final_state: str,
    ) -> None:
        normalized_nsu = f"{int(last_nsu):015d}"
        app_state.last_nsu = normalized_nsu
        app_state.last_max_nsu = normalized_nsu
        app_state.last_nsu_consumed = normalized_nsu
        app_state.last_max_nsu_seen = normalized_nsu
        app_state.last_sync_at = db_now()
        app_state.last_message = message
        app_state.local_blocked_until = None
        app_state.last_error_code = None
        app_state.last_error_message = None
        app_state.last_sync_state = final_state
        app_state.nsu_inconsistent = False
        app_state.state_updated_at = db_now()
        self.db.add(app_state)

    def _update_app_state_rate_limited(self, app_state: AppState, *, blocked_until: datetime, message: str) -> None:
        app_state.last_sync_at = db_now()
        app_state.last_message = message
        app_state.local_blocked_until = blocked_until
        app_state.last_error_code = "NFSE_RATE_LIMITED"
        app_state.last_error_message = message
        app_state.last_sync_state = "NFSE_RATE_LIMITED"
        app_state.state_updated_at = db_now()
        self.db.add(app_state)

    def _update_app_state_error(self, app_state: AppState, code: str, message: str) -> None:
        app_state.last_sync_at = db_now()
        app_state.last_message = message
        app_state.last_error_code = code
        app_state.last_error_message = message
        app_state.last_sync_state = "NFSE_ERROR"
        app_state.state_updated_at = db_now()
        self.db.add(app_state)


async def run_manual_nfse_sync(db: Session, filters: SyncRequest | None = None) -> SyncResponse:
    """Entry point used by the manual sync route."""
    service = NfseService(db)
    return await service.run_download(filters or SyncRequest())


def reset_manual_nfse_nsu_state(db: Session, payload: NsuResetRequest) -> NsuResetResponse:
    """Entry point used by the administrative recovery route."""
    service = NfseService(db)
    return service.reset_nsu_state(payload)

"""Operational NFS-e download orchestration for the home page and API."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import json
from pathlib import Path
from threading import Lock

from sqlalchemy.orm import Session

from app.cert_handler import CertificateHandler
from app.clients.nfse_client import (
    NfseAuthenticationError,
    NfseBatchProgress,
    NfseClient,
    NfseClientError,
    NfseConfigurationError,
    NfseFetchResult,
    NfseRateLimitError,
    NfseRemoteDocument,
    NfseSslError,
)
from app.config import settings
from app.constants import MAX_NFSE_PERIOD_DAYS, normalize_nfse_query_type
from app.models import AppState, Document, NfseCursorState, SyncLog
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
    xml_existing: int = 0
    pdf_existing: int = 0
    xml_errors: int = 0
    pdf_unavailable: int = 0
    pdf_rejected: int = 0
    pdf_errors: int = 0
    nfse_results: list[dict[str, str | None]] = field(default_factory=list)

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
    ADN_RETENTION_DAYS = 90
    NSU_INACTIVITY_WARNING_DAYS = 60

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
        cursor_state: NfseCursorState | None = None
        inactivity_warning: str | None = None
        initial_last_consumed_nsu = 0
        try:
            normalized = self._normalize_filters(filters or SyncRequest())
            date_from, date_to = self._resolve_period(normalized)
            normalized.date_from = date_from
            normalized.date_to = date_to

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

            start_nsu, start_nsu_source, latest_nsu_state, cursor_state = self._resolve_sequential_start_nsu(
                normalized.query_type
            )
            initial_last_consumed_nsu = max(0, int(cursor_state.last_consumed_nsu or "0")) if cursor_state else 0
            inactivity_warning = self._build_inactivity_warning(cursor_state, date_from=date_from, date_to=date_to)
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
                    "last_consumed_nsu": self._format_nsu_value(cursor_state.last_consumed_nsu if cursor_state else "0"),
                },
                ensure_ascii=True,
                sort_keys=True,
            )
            sync_log.state_before = json.dumps(
                {
                    "last_nsu": latest_nsu_state.last_nsu if latest_nsu_state else None,
                    "next_nsu": latest_nsu_state.next_nsu if latest_nsu_state else None,
                    "last_consumed_nsu": self._format_nsu_value(cursor_state.last_consumed_nsu if cursor_state else "0"),
                    "start_nsu": start_nsu,
                    "source": start_nsu_source,
                },
                ensure_ascii=True,
                sort_keys=True,
            )
            self.db.add(sync_log)
            self.db.commit()

            logger.info(
                "Fluxo NFS-e sob demanda iniciado. modo=%s tipo=%s periodo=%s..%s xml=%s pdf=%s start_nsu=%s origem_start_nsu=%s ultimo_nsu_consumido=%s destino=%s",
                settings.runtime_mode(),
                normalized.query_type,
                date_from,
                date_to,
                normalized.download_xml,
                normalized.download_pdf,
                start_nsu,
                start_nsu_source,
                cursor_state.last_consumed_nsu if cursor_state else "0",
                self.storage_service.get_root_path(),
            )
            logger.info("NSU inicial sequencial: %s (origem=%s)", start_nsu, start_nsu_source)
            if inactivity_warning:
                logger.warning(inactivity_warning)

            def persist_progress(progress: NfseBatchProgress) -> None:
                nonlocal latest_progress, latest_nsu_state, latest_progress_state, cursor_state
                latest_progress = progress
                cursor_state = self._save_cursor_progress(
                    query_type=normalized.query_type,
                    last_consumed_nsu=progress.last_nsu,
                    last_batch_docs=progress.batch_documents,
                    last_batch_min_date=progress.batch_date_min,
                    last_batch_max_date=progress.batch_date_max,
                    batches_processed=progress.batch_number,
                    documents_read=progress.documents_read,
                    documents_in_period=progress.documents_in_period,
                    stop_reason="batch_processed",
                    rate_limited=False,
                )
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
                fetch_result = await self._maybe_run_historical_recovery(
                    fetch_result=fetch_result,
                    normalized=normalized,
                    date_from=date_from,
                    date_to=date_to,
                    start_nsu=start_nsu,
                    max_batches=max_batches,
                )
            except NfseConfigurationError as exc:
                self._update_app_state_error(app_state, "NFSE_ENDPOINT_NOT_CONFIGURED", str(exc))
                return self._finish_with_error(
                    sync_log,
                    app_state=app_state,
                    message="O endpoint oficial da NFS-e nao esta configurado corretamente.",
                    error_code="API_CONFIGURATION_ERROR",
                    details=self._build_error_details(
                        query_type=normalized.query_type,
                        date_from=date_from,
                        date_to=date_to,
                        exception=exc,
                        extra_details=getattr(exc, "details", None),
                    ),
                )
            except NfseAuthenticationError as exc:
                error_code, user_message = self._classify_authentication_error(exc)
                self._update_app_state_error(app_state, error_code, str(exc))
                return self._finish_with_error(
                    sync_log,
                    app_state=app_state,
                    message=user_message,
                    error_code=error_code,
                    details=self._build_error_details(
                        query_type=normalized.query_type,
                        date_from=date_from,
                        date_to=date_to,
                        exception=exc,
                        extra_details=getattr(exc, "details", None),
                    ),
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
                    cursor_state = self._save_cursor_progress(
                        query_type=normalized.query_type,
                        last_consumed_nsu=latest_nsu_state.last_nsu,
                        last_batch_docs=latest_nsu_state.last_batch_docs,
                        last_batch_min_date=latest_nsu_state.last_batch_min_date,
                        last_batch_max_date=latest_nsu_state.last_batch_max_date,
                        batches_processed=latest_nsu_state.batches_processed,
                        documents_read=latest_nsu_state.documents_read,
                        documents_in_period=latest_nsu_state.documents_in_period,
                        stop_reason="rate_limited",
                        rate_limited=True,
                    )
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
                error_code = getattr(exc, "error_code", "API_HTTP_ERROR")
                user_message = self._build_client_error_message(exc)
                self._update_app_state_error(app_state, error_code, str(exc))
                return self._finish_with_error(
                    sync_log,
                    app_state=app_state,
                    message=user_message,
                    error_code=error_code,
                    details=self._build_error_details(
                        query_type=normalized.query_type,
                        date_from=date_from,
                        date_to=date_to,
                        exception=exc,
                        extra_details=getattr(exc, "details", None),
                    ),
                )
            except Exception as exc:
                self._update_app_state_error(app_state, "UNHANDLED_RUNTIME_ERROR", str(exc))
                return self._finish_with_error(
                    sync_log,
                    app_state=app_state,
                    message="Falha inesperada durante o download de NFS-e.",
                    error_code="UNHANDLED_RUNTIME_ERROR",
                    details=self._build_error_details(
                        query_type=normalized.query_type,
                        date_from=date_from,
                        date_to=date_to,
                        exception=exc,
                    ),
                )

            stats = await self._persist_documents(fetch_result.documents, normalized)
            state_last_nsu = (
                int(fetch_result.state_last_nsu)
                if fetch_result.state_last_nsu is not None
                else int(fetch_result.last_nsu or 0)
            )
            state_last_nsu = max(initial_last_consumed_nsu, state_last_nsu)
            safe_next_nsu = (
                int(fetch_result.state_next_nsu)
                if fetch_result.state_next_nsu is not None
                else self._next_nsu_from_fetch_result(fetch_result)
            )
            safe_next_nsu = max(state_last_nsu + 1, safe_next_nsu)
            if not self.client.use_mock:
                cursor_state = self._save_cursor_progress(
                    query_type=normalized.query_type,
                    last_consumed_nsu=state_last_nsu,
                    last_batch_docs=latest_progress.batch_documents if latest_progress else 0,
                    last_batch_min_date=latest_progress.batch_date_min if latest_progress else fetch_result.batch_date_min,
                    last_batch_max_date=latest_progress.batch_date_max if latest_progress else fetch_result.batch_date_max,
                    batches_processed=fetch_result.batches_processed,
                    documents_read=fetch_result.documents_read,
                    documents_in_period=fetch_result.docs_in_period,
                    stop_reason=fetch_result.stop_reason,
                    rate_limited=False,
                )
                latest_nsu_state = self.state_service.save_last_nsu(
                    company_cnpj=settings.company_cnpj,
                    query_type=normalized.query_type,
                    environment=settings.sefaz_env,
                    last_nsu=state_last_nsu,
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
                inactivity_warning=inactivity_warning,
            )
            summary_lines = self._build_summary_lines(
                fetch_result=fetch_result,
                stats=stats,
                query_type=normalized.query_type,
                date_from=date_from,
                date_to=date_to,
                progress_state=latest_progress_state,
                inactivity_warning=inactivity_warning,
            )
            message = self._build_user_message(
                fetch_result=fetch_result,
                stats=stats,
                start_nsu=start_nsu,
                date_from=date_from,
                date_to=date_to,
                progress_state=latest_progress_state,
                inactivity_warning=inactivity_warning,
            )
            response_success = stats.documents_failed == 0
            technical_code = fetch_result.search_warning_code
            technical_message = fetch_result.search_warning_message
            response_details = self._build_result_details(
                fetch_result=fetch_result,
                stats=stats,
                query_type=normalized.query_type,
                date_from=date_from,
                date_to=date_to,
                start_nsu_source=start_nsu_source,
                start_nsu=start_nsu,
                cursor_state=cursor_state,
                final_state=final_state,
                inactivity_warning=inactivity_warning,
                initial_last_consumed_nsu=initial_last_consumed_nsu,
            )

            sync_log.finished_at = db_now()
            sync_log.status = "sucesso" if response_success else "erro"
            sync_log.message = message
            sync_log.documents_found = fetch_result.docs_in_period
            sync_log.documents_saved = stats.documents_saved
            sync_log.documents_seen = fetch_result.documents_read
            sync_log.error_details = (
                json.dumps(
                    {
                        "error_code": technical_code,
                        "technical_message": technical_message,
                        "warnings": stats.warnings,
                    },
                    ensure_ascii=True,
                    sort_keys=True,
                )
                if technical_code
                else ("\n".join(stats.warnings) if stats.warnings else None)
            )
            sync_log.response_ult_nsu = str(fetch_result.last_nsu)
            sync_log.response_max_nsu = str(state_last_nsu)
            sync_log.sync_state = final_state
            sync_log.state_after = json.dumps(
                {
                    "last_nsu": state_last_nsu,
                    "next_nsu": safe_next_nsu,
                    "stop_reason": fetch_result.stop_reason,
                    "last_consumed_nsu": self._format_nsu_value(cursor_state.last_consumed_nsu if cursor_state else "0"),
                },
                ensure_ascii=True,
                sort_keys=True,
            )
            self.db.add(sync_log)

            if response_success:
                self._update_app_state_success(
                    app_state,
                    last_nsu=state_last_nsu,
                    message=message,
                    final_state=final_state,
                )
            else:
                self._update_app_state_error(
                    app_state,
                    technical_code or ("NFSE_PARTIAL_FAILURE" if stats.documents_saved > 0 else "NFSE_TOTAL_FAILURE"),
                    technical_message or message,
                )
            self.db.commit()

            logger.info(
                "NFS-e finalizado | tipo=%s | lotes=%s | docs_lidos=%s | docs_periodo=%s | recebidos_adn=%s | "
                "fora_tipo=%s | fora_periodo=%s | fora_busca=%s | xml=%s | pdf=%s | pdf_fallback=%s | "
                "pdf_rate_limited=%s | existentes=%s | last_nsu=%s | next_nsu=%s | stop_reason=%s | warning_code=%s | pdf_strategy=%s",
                normalized.query_type,
                fetch_result.batches_processed,
                fetch_result.documents_read,
                fetch_result.docs_in_period,
                fetch_result.adn_documents_received,
                fetch_result.filtered_out_by_direction,
                fetch_result.filtered_out_by_date,
                fetch_result.filtered_out_by_search,
                stats.xml_saved,
                stats.pdf_saved,
                stats.pdf_fallback_saved,
                stats.pdf_rate_limited,
                stats.existing_files,
                state_last_nsu,
                safe_next_nsu,
                fetch_result.stop_reason,
                technical_code,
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
                success=response_success,
                message=message,
                documents_found=fetch_result.docs_in_period,
                documents_saved=stats.documents_saved,
                error_code=technical_code,
                error_details=technical_code,
                details=response_details,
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
                last_nsu=str(state_last_nsu),
                next_nsu=str(safe_next_nsu),
                integration_status=fetch_result.integration_status,
                pdf_strategy=stats.pdf_strategy_summary,
                sync_state=final_state,
                stop_reason=fetch_result.stop_reason,
                query_type=normalized.query_type,
                alert_level="warning" if technical_code else ("error" if stats.documents_failed else "success"),
                period_from=date_from.isoformat(),
                period_to=date_to.isoformat(),
                batch_date_min=fetch_result.overall_date_min.isoformat() if fetch_result.overall_date_min else None,
                batch_date_max=fetch_result.overall_date_max.isoformat() if fetch_result.overall_date_max else None,
                progress_status=latest_progress_state.status if latest_progress_state else None,
                progress_message=self._progress_status_message(latest_progress_state) if latest_progress_state else None,
                summary_lines=summary_lines,
                nfse_results=stats.nfse_results,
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

    async def _maybe_run_historical_recovery(
        self,
        *,
        fetch_result: NfseFetchResult,
        normalized: SyncRequest,
        date_from: date,
        date_to: date,
        start_nsu: int,
        max_batches: int | None,
    ) -> NfseFetchResult:
        """Run a controlled older-NSU scan when the saved cursor is already at the API edge."""
        if self.client.use_mock:
            return fetch_result
        if max_batches is not None:
            return fetch_result
        if not bool(getattr(settings, "nfse_historical_recovery_enabled", True)):
            return fetch_result
        if start_nsu <= 0:
            return fetch_result
        if fetch_result.api_documents_found or not fetch_result.reached_end:
            return fetch_result
        if fetch_result.stop_reason != "api_no_documents":
            return fetch_result

        recovery_start_nsu = settings.get_nfse_historical_recovery_start_nsu()
        if recovery_start_nsu >= start_nsu:
            return fetch_result

        recovery_batches = max(1, int(getattr(settings, "nfse_historical_recovery_max_batches", 150) or 150))
        logger.warning(
            "Iniciando recuperacao historica controlada NFS-e. tipo=%s periodo=%s..%s cursor_start_nsu=%s recovery_start_nsu=%s max_batches=%s",
            normalized.query_type,
            date_from,
            date_to,
            start_nsu,
            recovery_start_nsu,
            recovery_batches,
        )
        recovery_result = await self.client.list_documents(
            query_type=normalized.query_type,
            date_from=date_from,
            date_to=date_to,
            search_text=normalized.search_text,
            start_nsu=recovery_start_nsu,
            max_batches=recovery_batches,
            progress_callback=None,
        )
        recovery_result.search_attempts = [
            *list(fetch_result.search_attempts or []),
            {
                "attempt": "historical_recovery",
                "reason": "saved_cursor_had_no_new_documents",
                "query_type": normalized.query_type,
                "date_from": date_from.isoformat(),
                "date_to": date_to.isoformat(),
                "start_nsu": recovery_start_nsu,
                "end_nsu": recovery_result.end_nsu or recovery_result.last_nsu,
                "next_nsu": recovery_result.next_nsu,
                "batches_processed": recovery_result.batches_processed,
                "stop_reason": recovery_result.stop_reason,
                "reached_end": recovery_result.reached_end,
                "api_documents_found": recovery_result.api_documents_found,
                "documents_received_from_adn": recovery_result.adn_documents_received,
                "documents_read": recovery_result.documents_read,
                "docs_in_period": recovery_result.docs_in_period,
            },
        ]
        recovery_result.warnings = [
            *list(fetch_result.warnings or []),
            *list(recovery_result.warnings or []),
        ]
        recovery_result.search_warning_code = recovery_result.search_warning_code or "HISTORICAL_RECOVERY"
        recovery_result.search_warning_message = (
            recovery_result.search_warning_message
            or "A consulta usou recuperacao historica porque o cursor salvo ja estava sem novos documentos."
        )

        if recovery_result.docs_in_period > 0:
            logger.info(
                "Recuperacao historica encontrou documentos. tipo=%s periodo=%s..%s docs=%s batches=%s last_nsu=%s",
                normalized.query_type,
                date_from,
                date_to,
                recovery_result.docs_in_period,
                recovery_result.batches_processed,
                recovery_result.last_nsu,
            )
            return recovery_result

        if recovery_result.api_documents_found:
            logger.info(
                "Recuperacao historica processou documentos, mas ainda nao encontrou notas no periodo. tipo=%s periodo=%s..%s batches=%s intervalo=%s..%s",
                normalized.query_type,
                date_from,
                date_to,
                recovery_result.batches_processed,
                recovery_result.overall_date_min,
                recovery_result.overall_date_max,
            )
            return recovery_result

        logger.info(
            "Recuperacao historica nao retornou documentos. Mantendo resultado original do cursor. tipo=%s periodo=%s..%s",
            normalized.query_type,
            date_from,
            date_to,
        )
        return fetch_result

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
        legacy_state = self.state_service.reset_last_nsu(
            company_cnpj=settings.company_cnpj,
            query_type=query_type,
            environment=settings.sefaz_env,
            target_nsu=target_nsu,
        )
        cursor_state = self._get_or_create_cursor_state(query_type, legacy_state=legacy_state)
        cursor_state.last_consumed_nsu = f"{legacy_state.last_nsu:015d}"
        cursor_state.last_batch_docs = 0
        cursor_state.last_batch_min_date = None
        cursor_state.last_batch_max_date = None
        cursor_state.batches_processed = 0
        cursor_state.documents_read = 0
        cursor_state.documents_in_period = 0
        cursor_state.last_stop_reason = "manual_reset"
        cursor_state.last_rate_limited = False
        cursor_state.updated_at = db_now()
        self.db.add(cursor_state)
        self.db.commit()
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
        logger.warning(
            "Cursor NSU reiniciado manualmente. tipo=%s target_nsu=%s last_consumed_nsu=%s cursor_id=%s",
            query_type,
            target_nsu,
            cursor_state.last_consumed_nsu,
            cursor_state.id,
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
            if not self._document_matches_requested_filters(document, filters):
                logger.warning(
                    "Documento retornado pelo client foi ignorado antes do salvamento por nao bater com os filtros. "
                    "nsu=%s tipo=%s emissao=%s filtro_tipo=%s periodo=%s..%s termo=%s",
                    document.nsu,
                    document.query_type,
                    document.issue_date,
                    filters.query_type,
                    filters.date_from,
                    filters.date_to,
                    filters.search_text,
                )
                continue
            await self._persist_raw_cache(document, stats)
            if document.query_type not in {"recebidas", "emitidas"}:
                stats.warnings.append(
                    f"NSU {document.nsu or document.document_id} salvo apenas em cache: classificacao indefinida."
                )
                continue
            result = self._build_nfse_result(document)
            if filters.download_xml:
                xml_result = await self._persist_xml(document, stats)
                self._apply_status_result(result, "xml", xml_result)
            else:
                result["xml_status"] = "already_existed"
            if filters.download_pdf:
                pdf_result = await self._persist_pdf(document, stats)
                self._apply_status_result(result, "pdf", pdf_result)
            else:
                result["pdf_status"] = "unavailable"
                result["pdf_unavailable_reason"] = "PDF nao solicitado nesta execucao."
                stats.pdf_unavailable += 1
            stats.nfse_results.append(result)
        return stats

    def _build_nfse_result(self, document: NfseRemoteDocument) -> dict[str, str | None]:
        nfse_key = str(document.access_key or document.number or document.nsu or document.document_id or "")
        return {
            "nfse_key": nfse_key,
            "numero": str(document.number or nfse_key[:15] or "SEM_NUMERO"),
            "tomador": document.recipient_name or "SEM_TOMADOR",
            "data_emissao": document.issue_date.strftime("%Y-%m-%d"),
            "xml_status": "error",
            "pdf_status": "unavailable",
            "pdf_unavailable_reason": "PDF nao processado.",
        }

    @staticmethod
    def _apply_status_result(
        result: dict[str, str | None],
        file_format: str,
        status_result: tuple[str, str | None] | None,
    ) -> None:
        if status_result is None:
            return
        status, reason = status_result
        if file_format == "xml":
            result["xml_status"] = status
            return
        result["pdf_status"] = status
        result["pdf_unavailable_reason"] = None if status in {"new", "already_existed"} else reason

    @staticmethod
    def _document_matches_requested_filters(document: NfseRemoteDocument, filters: SyncRequest) -> bool:
        if document.query_type != filters.query_type:
            return False
        issue_day = document.issue_date.date()
        if filters.date_from and issue_day < filters.date_from:
            return False
        if filters.date_to and issue_day > filters.date_to:
            return False
        search = (filters.search_text or "").strip().lower()
        if search:
            haystack = " ".join(
                str(value or "").lower()
                for value in (
                    document.access_key,
                    document.number,
                    document.series,
                    document.issuer_name,
                    document.issuer_cnpj,
                    document.recipient_name,
                    document.recipient_cnpj,
                    document.document_id,
                )
            )
            if search not in haystack:
                return False
        return True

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

    async def _persist_xml(self, document: NfseRemoteDocument, stats: PersistStats) -> tuple[str, str | None]:
        xml_content = document.xml_content
        if not xml_content and document.access_key:
            xml_content = await self.client.download_xml_by_access_key(document.access_key)

        if not xml_content:
            stats.documents_failed += 1
            stats.xml_errors += 1
            reason = f"Falha ao obter o XML oficial da NFS-e {document.number}."
            stats.warnings.append(reason)
            return "error", reason

        try:
            outcome = self.storage_service.save_xml(document, xml_content)
        except ValueError as exc:
            stats.xml_errors += 1
            reason = f"NSU {document.nsu or document.document_id} ignorado na pasta final: {exc}"
            stats.warnings.append(reason)
            return "error", reason
        except OSError as exc:
            stats.documents_failed += 1
            stats.xml_errors += 1
            reason = f"Nao foi possivel salvar em {self.storage_service.get_root_path()}. Verifique a pasta de rede. ({exc})"
            stats.warnings.append(reason)
            return "error", reason
        document.xml_file_path = str(outcome.path)
        self._apply_save_outcome(document=document, file_format="XML", outcome=outcome, stats=stats)
        return ("already_existed" if outcome.already_exists else "new"), None

    async def _persist_pdf(self, document: NfseRemoteDocument, stats: PersistStats) -> tuple[str, str | None]:
        try:
            resolution = await self.pdf_service.resolve_pdf(self.client, document)
        except NfseRateLimitError as exc:
            stats.pdf_rate_limited += 1
            stats.pdf_unavailable += 1
            self.state_service.save_rate_limit(
                company_cnpj=settings.company_cnpj,
                environment=settings.sefaz_env,
                blocked_until=exc.blocked_until,
                reason="HTTP 429 - limite temporario da API oficial NFS-e durante PDF",
                last_status=429,
                endpoint=exc.endpoint,
                retry_after_seconds=exc.retry_after_seconds,
            )
            self._update_app_state_rate_limited(
                self._get_or_create_app_state(),
                blocked_until=exc.blocked_until,
                message=self._build_rate_limit_message(exc.blocked_until),
            )
            message = (
                f"PDF bloqueado por rate limit (429) para NSU={document.nsu}. "
                "XML foi salvo. PDF sera ignorado nesta execucao."
            )
            stats.warnings.append(message)
            logger.warning(message)
            return "unavailable", message
        except Exception as exc:
            stats.documents_failed += 1
            stats.pdf_errors += 1
            reason = f"Erro ao gerar PDF para NSU={document.nsu}: {exc}"
            stats.warnings.append(reason)
            logger.error("Erro ao gerar PDF para NSU=%s: %s", document.nsu, exc, exc_info=True)
            return "error", reason

        if resolution.content is None:
            logger.warning("Skipping PDF save for NSU=%s: invalid or missing content", document.nsu)
            stats.pdf_unavailable += 1
            reason = resolution.warning or f"Falha ao obter o PDF da NFS-e {document.number}."
            stats.warnings.append(reason)
            return "unavailable", reason

        if not isinstance(resolution.content, bytes) or not resolution.content.startswith(b"%PDF"):
            logger.warning("Skipping PDF save for NSU=%s: invalid or missing content", document.nsu)
            stats.pdf_rejected += 1
            reason = f"PDF invalido para a NFS-e {document.number}."
            stats.warnings.append(reason)
            return "rejected", reason

        try:
            outcome = self.storage_service.save_pdf(document, resolution.content)
        except ValueError as exc:
            stats.documents_failed += 1
            stats.pdf_rejected += 1
            reason = f"PDF rejeitado para a NFS-e {document.number}: {exc}"
            stats.warnings.append(reason)
            return "rejected", reason
        except OSError as exc:
            stats.documents_failed += 1
            stats.pdf_errors += 1
            reason = f"Nao foi possivel salvar em {self.storage_service.get_root_path()}. Verifique a pasta de rede. ({exc})"
            stats.warnings.append(reason)
            return "error", reason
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
        return ("already_existed" if outcome.already_exists else "new"), None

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
            if file_format == "XML":
                stats.xml_existing += 1
            else:
                stats.pdf_existing += 1
            logger.info(
                "Documento ignorado por ja existir localmente. nsu=%s formato=%s caminho=%s total_existentes=%s",
                document.nsu,
                file_format,
                outcome.path,
                stats.existing_files,
            )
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
                error_code="DOWNLOAD_FORMAT_REQUIRED",
                error_details="DOWNLOAD_FORMAT_REQUIRED",
                storage_path=str(self.storage_service.get_root_path()),
                details={"log_hint": str(settings.get_log_file_path())},
            )

        if date_from > date_to:
            return SyncResponse(
                success=False,
                message="A data inicial nao pode ser maior que a data final.",
                documents_found=0,
                documents_saved=0,
                error_code="INVALID_DATE_RANGE",
                error_details="INVALID_DATE_RANGE",
                storage_path=str(self.storage_service.get_root_path()),
                details={"log_hint": str(settings.get_log_file_path())},
            )

        period_days = (date_to - date_from).days + 1
        if period_days > MAX_NFSE_PERIOD_DAYS:
            return SyncResponse(
                success=False,
                message="O periodo informado nao pode ser superior a 30 dias.",
                documents_found=0,
                documents_saved=0,
                error_code="NFSE_PERIOD_TOO_LARGE",
                error_details="NFSE_PERIOD_TOO_LARGE",
                storage_path=str(self.storage_service.get_root_path()),
                details={"log_hint": str(settings.get_log_file_path())},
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
        error_code: str,
        details: dict[str, object] | None = None,
    ) -> SyncResponse:
        log_details = details or {}
        logger.error(
            "Falha na consulta manual NFS-e. error_code=%s query_type=%s periodo=%s..%s ambiente=%s cert_cnpj=%s exc_type=%s detalhe=%s",
            error_code,
            log_details.get("query_type"),
            log_details.get("date_from"),
            log_details.get("date_to"),
            log_details.get("environment"),
            log_details.get("certificate_cnpj"),
            log_details.get("exception_type"),
            log_details.get("technical_message"),
            exc_info=True if log_details.get("exception_type") else False,
        )
        sync_log.finished_at = db_now()
        sync_log.status = "erro"
        sync_log.message = message
        sync_log.error_details = json.dumps(
            {"error_code": error_code, **log_details},
            ensure_ascii=True,
            sort_keys=True,
        )
        sync_log.sync_state = "NFSE_ERROR"
        self.db.add(sync_log)
        self.db.add(app_state)
        self.db.commit()
        return SyncResponse(
            success=False,
            message=message,
            documents_found=0,
            documents_saved=0,
            error_code=error_code,
            error_details=error_code,
            details=details,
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
            error_code="NFSE_RATE_LIMITED",
            error_details=error_details,
            blocked_until=blocked_until,
            blocked_reason=blocked_reason,
            seconds_remaining=seconds_remaining,
            storage_path=str(self.storage_service.get_root_path()),
            alert_level="warning",
            sync_state="NFSE_RATE_LIMITED",
            details={
                "environment": settings.sefaz_env,
                "log_hint": str(settings.get_log_file_path()),
                "blocked_until": blocked_until.isoformat() if blocked_until else None,
            },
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
            error_code="NFSE_QUERY_ALREADY_RUNNING",
            error_details="NFSE_QUERY_ALREADY_RUNNING",
            storage_path=str(self.storage_service.get_root_path()),
            alert_level="warning",
            sync_state="NFSE_RUNNING",
            details={
                "environment": settings.sefaz_env,
                "log_hint": str(settings.get_log_file_path()),
            },
        )

    @staticmethod
    def _classify_authentication_error(error: NfseAuthenticationError) -> tuple[str, str]:
        if isinstance(error, NfseSslError):
            return "SSL_ERROR", "Falha SSL/mTLS ao acessar a API oficial da NFS-e."

        normalized = str(error).lower()
        if "certificado" in normalized:
            return (
                "AUTH_ERROR",
                "Certificado digital invalido ou expirado. Verifique o arquivo e a senha.",
            )
        return "AUTH_ERROR", "Acesso negado pelo servico oficial. Verifique o certificado e o CNPJ."

    @staticmethod
    def _build_client_error_message(error: NfseClientError) -> str:
        code = getattr(error, "error_code", "API_HTTP_ERROR")
        if code == "SSL_ERROR":
            return "Falha SSL/mTLS ao consultar o servico oficial da NFS-e."
        if code == "API_PARSE_ERROR":
            return "A API oficial da NFS-e retornou um conteudo inesperado."
        if code == "API_CONFIGURATION_ERROR":
            return "O endpoint oficial da NFS-e nao esta configurado corretamente."
        return "Nao foi possivel consultar o servico oficial da NFS-e."

    def _build_error_details(
        self,
        *,
        query_type: str,
        date_from: date,
        date_to: date,
        exception: Exception,
        extra_details: dict[str, object] | None = None,
    ) -> dict[str, object]:
        cert_payload = CertificateHandler(settings).health_payload()
        details: dict[str, object] = {
            "query_type": query_type,
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "environment": settings.sefaz_env,
            "certificate_cnpj": cert_payload.get("cert_subject_cnpj"),
            "exception_type": type(exception).__name__,
            "technical_message": str(exception),
            "log_hint": str(settings.get_log_file_path()),
        }
        if extra_details:
            for key, value in extra_details.items():
                if value is not None:
                    details[key] = value
        return details

    def _build_result_details(
        self,
        *,
        fetch_result: NfseFetchResult,
        stats: PersistStats,
        query_type: str,
        date_from: date,
        date_to: date,
        start_nsu_source: str,
        start_nsu: int,
        cursor_state: NfseCursorState | None,
        final_state: str,
        inactivity_warning: str | None,
        initial_last_consumed_nsu: int,
    ) -> dict[str, object]:
        return {
            "query_type": query_type,
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "environment": settings.sefaz_env,
            "result_code": final_state.removeprefix("NFSE_"),
            "start_nsu": start_nsu,
            "end_nsu": fetch_result.end_nsu or fetch_result.last_nsu,
            "next_nsu": fetch_result.next_nsu,
            "start_nsu_source": start_nsu_source,
            "last_consumed_nsu_before": initial_last_consumed_nsu,
            "last_consumed_nsu_after": max(0, int(cursor_state.last_consumed_nsu or "0")) if cursor_state else 0,
            "batches_processed": fetch_result.batches_processed,
            "stop_reason": fetch_result.stop_reason,
            "adn_statuses": fetch_result.adn_statuses,
            "inactivity_warning": inactivity_warning,
            "documents_received_from_adn": fetch_result.adn_documents_received,
            "documents_read": fetch_result.documents_read,
            "filtered_in": fetch_result.docs_in_period,
            "filtered_out_by_direction": fetch_result.filtered_out_by_direction,
            "filtered_out_by_date": fetch_result.filtered_out_by_date,
            "filtered_out_by_search": fetch_result.filtered_out_by_search,
            "filtered_out_existing": stats.existing_files,
            "documents_saved": stats.documents_saved,
            "xml_saved": stats.xml_saved,
            "pdf_saved": stats.pdf_saved,
            "xml_existing": stats.xml_existing,
            "pdf_existing": stats.pdf_existing,
            "xml_errors": stats.xml_errors,
            "pdf_unavailable": stats.pdf_unavailable,
            "pdf_rejected": stats.pdf_rejected,
            "pdf_errors": stats.pdf_errors,
            "pdf_fallback_saved": stats.pdf_fallback_saved,
            "nfse_results_count": len(stats.nfse_results),
            "search_attempts": fetch_result.search_attempts,
            "search_warning_code": fetch_result.search_warning_code,
            "search_warning_message": fetch_result.search_warning_message,
            "log_hint": str(settings.get_log_file_path()),
        }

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
        inactivity_warning: str | None,
    ) -> list[str]:
        if inactivity_warning:
            status_label = "concluido com aviso de inatividade do certificado"
        elif fetch_result.reached_end:
            status_label = "sincronizado ate o NSU mais recente"
        elif fetch_result.stop_reason in {"max_batches_reached", "max_docs_reached", "max_empty_filter_batches_reached"}:
            status_label = "parcial; mais NSUs podem permanecer pendentes"
        elif progress_state and progress_state.status == "ainda_nao_alcancou_periodo":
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
            f"Recebidas da ADN: {fetch_result.adn_documents_received}",
            f"XML salvos: {stats.xml_saved}",
            f"XML ja existentes: {stats.xml_existing}",
            f"XML com erro: {stats.xml_errors}",
            f"PDF salvos: {stats.pdf_saved}",
            f"PDF ja existentes: {stats.pdf_existing}",
            f"PDF indisponiveis: {stats.pdf_unavailable}",
            f"PDF rejeitados: {stats.pdf_rejected}",
            f"PDF com erro: {stats.pdf_errors}",
            f"PDF bloqueados por rate limit: {stats.pdf_rate_limited}",
            f"Ignoradas: {stats.existing_files}",
            f"Erros: {stats.documents_failed}",
            f"Lotes percorridos: {fetch_result.batches_processed}",
            f"Documentos lidos: {fetch_result.documents_read}",
            f"Filtradas fora do tipo: {fetch_result.filtered_out_by_direction}",
            f"Filtradas fora do periodo: {fetch_result.filtered_out_by_date}",
            f"Filtradas por busca: {fetch_result.filtered_out_by_search}",
            f"NSU atual: {next_nsu}",
            f"Estrategia de PDF: {stats.pdf_strategy_summary}",
            f"Motivo da parada: {self._translate_stop_reason(fetch_result.stop_reason)}",
        ]
        if inactivity_warning:
            summary.append("Observacao: houve alerta de inatividade prolongada do certificado/NSU")

        if fetch_result.overall_date_min or fetch_result.overall_date_max:
            min_label = fetch_result.overall_date_min.strftime("%d/%m/%Y") if fetch_result.overall_date_min else "---"
            max_label = fetch_result.overall_date_max.strftime("%d/%m/%Y") if fetch_result.overall_date_max else "---"
            summary.append(f"Periodo dos documentos processados: {min_label} a {max_label}")
        if fetch_result.search_warning_code:
            summary.append(f"Codigo tecnico: {fetch_result.search_warning_code}")
        if fetch_result.search_warning_message:
            summary.append(f"Diagnostico tecnico: {fetch_result.search_warning_message}")
        if progress_state:
            summary.append(f"Progresso da consulta: {self._progress_status_message(progress_state)}")
        for warning in stats.warnings[:5]:
            summary.append(f"Aviso: {warning}")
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
        inactivity_warning: str | None,
    ) -> str:
        progress_message = self._progress_status_message(progress_state)

        if inactivity_warning:
            return inactivity_warning

        if not fetch_result.api_documents_found and fetch_result.reached_end:
            return (
                "Consulta concluida sem documentos para o periodo informado. "
                f"A API oficial nao retornou novos documentos a partir do NSU {start_nsu}. "
                "A distribuicao NFS-e e sequencial por NSU; periodos anteriores ao cursor salvo "
                "nao sao pesquisados novamente automaticamente. "
                f"NSU atual: {self._next_nsu_from_fetch_result(fetch_result)}."
            )

        if fetch_result.docs_in_period == 0:
            data_min = fetch_result.overall_date_min.strftime("%d/%m/%Y") if fetch_result.overall_date_min else "---"
            data_max = fetch_result.overall_date_max.strftime("%d/%m/%Y") if fetch_result.overall_date_max else "---"
            nsu_atual = self._next_nsu_from_fetch_result(fetch_result)
            recovery_note = (
                " Foi feita uma recuperacao historica a partir de NSU antigo."
                if fetch_result.search_warning_code == "HISTORICAL_RECOVERY"
                else ""
            )
            if progress_state and progress_state.status == "ainda_nao_alcancou_periodo":
                return (
                    f"Nenhuma NFS-e encontrada no periodo {date_from:%d/%m/%Y} a {date_to:%d/%m/%Y} nos lotes processados. "
                    "A consulta da API ainda esta em documentos antigos. "
                    f"Periodo dos documentos processados: {data_min} a {data_max}. "
                    f"NSU atual: {nsu_atual}.{recovery_note} Tente executar novamente para continuar avancando pelo historico. "
                    f"{progress_message}"
                )
            if progress_state and progress_state.status == "periodo_ultrapassado_sem_match":
                technical_suffix = (
                    f" Codigo tecnico: {fetch_result.search_warning_code}."
                    if fetch_result.search_warning_code
                    else ""
                )
                return (
                    f"Nenhuma NFS-e encontrada no periodo {date_from:%d/%m/%Y} a {date_to:%d/%m/%Y} nos lotes processados. "
                    f"Periodo dos documentos processados: {data_min} a {data_max}. "
                    f"NSU atual: {nsu_atual}.{recovery_note} Tente ampliar o periodo ou executar uma nova consulta."
                    f"{technical_suffix}"
                )
            technical_suffix = (
                f" Codigo tecnico: {fetch_result.search_warning_code}."
                if fetch_result.search_warning_code
                else ""
            )
            return (
                "A API retornou documentos, mas nenhum deles pertencia ao periodo filtrado nos lotes processados. "
                f"Nenhuma NFS-e encontrada no periodo {date_from:%d/%m/%Y} a {date_to:%d/%m/%Y} nos lotes processados. "
                f"Periodo dos documentos processados: {data_min} a {data_max}. "
                f"NSU atual: {nsu_atual}.{recovery_note} O app percorreu {fetch_result.batches_processed} lote(s) a partir do NSU {fetch_result.start_nsu}."
                f"{technical_suffix}"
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

        if stats.xml_saved > 0 and stats.pdf_saved == 0 and stats.warnings:
            return (
                f"{fetch_result.docs_in_period} NFS-e encontradas. "
                f"{stats.xml_saved} XML(s) salvo(s). Nenhum PDF oficial foi retornado pelo servico DANFSe nesta execucao."
            )

        if stats.xml_saved > 0 and stats.pdf_saved > 0 and stats.pdf_saved < fetch_result.docs_in_period:
            missing_pdf = max(0, fetch_result.docs_in_period - stats.pdf_saved)
            return (
                f"{fetch_result.docs_in_period} NFS-e encontradas. "
                f"{stats.xml_saved} XML(s) salvo(s) e {stats.pdf_saved} PDF(s) oficial(is) salvo(s). "
                f"{missing_pdf} PDF(s) oficial(is) nao foram retornados pelo servico DANFSe nesta execucao."
            )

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
        inactivity_warning: str | None = None,
    ) -> str:
        if stats.documents_failed > 0 and stats.documents_saved == 0:
            return "NFSE_TOTAL_FAILURE"
        if stats.documents_failed > 0 and stats.documents_saved > 0:
            return "NFSE_PARTIAL_FAILURE"
        if inactivity_warning:
            return "NFSE_SYNC_CERTIFICATE_INACTIVITY_WARNING"
        if fetch_result.reached_end:
            return "NFSE_SYNC_COMPLETED_UP_TO_LATEST_NSU"
        if progress_state and progress_state.status in {"ainda_nao_alcancou_periodo", "periodo_ultrapassado_sem_match"}:
            return "NFSE_SYNC_PARTIAL_BATCH_LIMIT_REACHED"
        if fetch_result.stop_reason in {"max_batches_reached", "max_docs_reached", "max_empty_filter_batches_reached"}:
            return "NFSE_SYNC_PARTIAL_BATCH_LIMIT_REACHED"
        return "NFSE_SYNC_PARTIAL_BATCH_LIMIT_REACHED"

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

    def _resolve_sequential_start_nsu(
        self,
        query_type: str,
    ) -> tuple[int, str, NsuState | None, NfseCursorState]:
        legacy_state = self.state_service.get_nsu_state(
            company_cnpj=settings.company_cnpj,
            query_type=query_type,
            environment=settings.sefaz_env,
        )
        cursor_state = self._get_or_create_cursor_state(query_type, legacy_state=legacy_state)
        if (
            legacy_state is not None
            and legacy_state.stop_reason == "manual_reset"
            and legacy_state.updated_at is not None
            and (cursor_state.updated_at is None or legacy_state.updated_at > cursor_state.updated_at)
        ):
            cursor_state.last_consumed_nsu = f"{max(0, int(legacy_state.last_nsu)):015d}"
            cursor_state.last_batch_docs = 0
            cursor_state.last_batch_min_date = None
            cursor_state.last_batch_max_date = None
            cursor_state.batches_processed = 0
            cursor_state.documents_read = 0
            cursor_state.documents_in_period = 0
            cursor_state.last_stop_reason = "manual_reset"
            cursor_state.last_rate_limited = False
            cursor_state.updated_at = legacy_state.updated_at
            self.db.add(cursor_state)
            self.db.commit()
            self.db.refresh(cursor_state)
            logger.warning(
                "Cursor principal sincronizado a partir de reset manual legado. tipo=%s last_consumed_nsu=%s",
                query_type,
                cursor_state.last_consumed_nsu,
            )
        last_consumed_nsu = max(0, int(cursor_state.last_consumed_nsu or "0"))
        start_nsu = 0 if last_consumed_nsu <= 0 else last_consumed_nsu + 1
        start_source = "database_cursor"
        if last_consumed_nsu <= 0:
            start_source = "database_cursor_default_zero"
        logger.info(
            "Cursor sequencial resolvido. tipo=%s last_consumed_nsu=%s start_nsu=%s origem=%s",
            query_type,
            last_consumed_nsu,
            start_nsu,
            start_source,
        )
        return start_nsu, start_source, legacy_state, cursor_state

    def _get_or_create_cursor_state(
        self,
        query_type: str,
        *,
        legacy_state: NsuState | None = None,
    ) -> NfseCursorState:
        normalized_type = normalize_nfse_query_type(query_type)
        target_cnpj = settings.company_cnpj or ""
        cursor_state = (
            self.db.query(NfseCursorState)
            .filter(
                NfseCursorState.company_cnpj == target_cnpj,
                NfseCursorState.query_type == normalized_type,
                NfseCursorState.sefaz_env == settings.sefaz_env,
            )
            .order_by(NfseCursorState.id.asc())
            .first()
        )
        if cursor_state is not None:
            return cursor_state

        app_state = self._get_or_create_app_state()
        imported_last_nsu = max(0, int(legacy_state.last_nsu)) if legacy_state is not None else 0
        if imported_last_nsu <= 0:
            imported_last_nsu = max(0, int(str(app_state.last_nsu_consumed or "0") or "0"))
        cursor_state = NfseCursorState(
            company_cnpj=target_cnpj,
            query_type=normalized_type,
            sefaz_env=settings.sefaz_env,
            last_consumed_nsu=f"{imported_last_nsu:015d}",
            last_batch_docs=legacy_state.last_batch_docs if legacy_state is not None else 0,
            last_batch_min_date=legacy_state.last_batch_min_date if legacy_state is not None else None,
            last_batch_max_date=legacy_state.last_batch_max_date if legacy_state is not None else None,
            batches_processed=legacy_state.batches_processed if legacy_state is not None else 0,
            documents_read=legacy_state.documents_read if legacy_state is not None else 0,
            documents_in_period=legacy_state.documents_in_period if legacy_state is not None else 0,
            last_stop_reason=(
                legacy_state.stop_reason
                if legacy_state is not None
                else (app_state.last_sync_state or "initial_state")
            ),
            last_rate_limited=(
                legacy_state.rate_limited
                if legacy_state is not None
                else bool(app_state.last_error_code == "NFSE_RATE_LIMITED")
            ),
            updated_at=legacy_state.updated_at if legacy_state is not None else app_state.last_sync_at,
        )
        self.db.add(cursor_state)
        self.db.commit()
        self.db.refresh(cursor_state)
        logger.info(
            "Cursor sequencial criado. tipo=%s cnpj=%s ambiente=%s last_consumed_nsu=%s origem=%s",
            normalized_type,
            target_cnpj or "sem_cnpj",
            settings.sefaz_env,
            cursor_state.last_consumed_nsu,
            "legacy_state" if legacy_state is not None else "fresh_zero",
        )
        return cursor_state

    def _save_cursor_progress(
        self,
        *,
        query_type: str,
        last_consumed_nsu: int,
        last_batch_docs: int,
        last_batch_min_date: datetime | None,
        last_batch_max_date: datetime | None,
        batches_processed: int,
        documents_read: int,
        documents_in_period: int,
        stop_reason: str,
        rate_limited: bool,
    ) -> NfseCursorState:
        cursor_state = self._get_or_create_cursor_state(query_type)
        cursor_state.last_consumed_nsu = f"{max(0, int(last_consumed_nsu)):015d}"
        cursor_state.last_batch_docs = max(0, int(last_batch_docs))
        cursor_state.last_batch_min_date = last_batch_min_date
        cursor_state.last_batch_max_date = last_batch_max_date
        cursor_state.batches_processed = max(0, int(batches_processed))
        cursor_state.documents_read = max(0, int(documents_read))
        cursor_state.documents_in_period = max(0, int(documents_in_period))
        cursor_state.last_stop_reason = stop_reason
        cursor_state.last_rate_limited = bool(rate_limited)
        self.db.add(cursor_state)
        self.db.commit()
        self.db.refresh(cursor_state)
        return cursor_state

    def _build_inactivity_warning(
        self,
        cursor_state: NfseCursorState | None,
        *,
        date_from: date,
        date_to: date,
    ) -> str | None:
        if self.client.use_mock or cursor_state is None or cursor_state.updated_at is None:
            return None
        age_days = max(0, (db_now() - cursor_state.updated_at).days)
        if age_days < self.NSU_INACTIVITY_WARNING_DAYS:
            return None

        retention_start = db_now().date() - timedelta(days=self.ADN_RETENTION_DAYS)
        warning = (
            "Aviso ADN/NFS-e: o ultimo NSU consumido ficou sem atualizacao por "
            f"{age_days} dias (ultima referencia em {cursor_state.updated_at:%Y-%m-%d %H:%M:%S}). "
            "A documentacao oficial informa que, apos mais de 60 dias sem consulta, a geracao de NSU pode "
            "reiniciar a partir da primeira consulta seguinte. A distribuicao nacional tambem disponibiliza "
            f"apenas os ultimos 90 dias (janela aproximada desde {retention_start:%Y-%m-%d})."
        )
        if date_from < retention_start or date_to < retention_start:
            warning += (
                f" O periodo solicitado {date_from:%Y-%m-%d}..{date_to:%Y-%m-%d} toca datas fora dessa janela."
            )
        return warning

    @staticmethod
    def _format_nsu(value: int | None) -> str | None:
        if value is None:
            return None
        return f"{int(value):015d}"

    @staticmethod
    def _format_nsu_value(value: str | int | None) -> str:
        return f"{max(0, int(value or 0)):015d}"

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
    def _merge_min_datetime(current: datetime | None, incoming: datetime | None) -> datetime | None:
        if current is None:
            return incoming
        if incoming is None:
            return current
        return min(current, incoming)

    @staticmethod
    def _merge_max_datetime(current: datetime | None, incoming: datetime | None) -> datetime | None:
        if current is None:
            return incoming
        if incoming is None:
            return current
        return max(current, incoming)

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
            "sem_documentos_na_api": (
                "A API oficial nao retornou documentos nos lotes consultados. "
                "A busca principal segue o cursor NSU salvo; quando um periodo antigo for solicitado, "
                "o app tenta uma recuperacao historica controlada a partir de NSU anterior."
            ),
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

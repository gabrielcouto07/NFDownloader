"""
Document synchronization service.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import Enum
from math import ceil
from threading import Lock
from typing import Any

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.cert_handler import CertificateHandler
from app.constants import REAL_IMPLEMENTED_DOCUMENT_FAMILIES, normalize_document_family, normalize_simple_status
from app.config import settings
from app.dist_parser import DistributionParser, ParsedDocument
from app.models import AppState, Document, SyncLog
from app.schemas import NsuResetRequest, NsuResetResponse, SyncRequest, SyncResponse
from app.legacy.sefaz_client import SefazClient
from app.services.storage_service import storage_manager
from app.utils import db_now, format_block_until, logger


SYNC_GUARD = Lock()


class RealSyncState(str, Enum):
    """Explicit states used by the real synchronization flow."""

    IDLE = "IDLE"
    CERT_VALIDATED = "CERT_VALIDATED"
    READY_TO_QUERY = "READY_TO_QUERY"
    QUERY_BLOCKED_LOCAL = "QUERY_BLOCKED_LOCAL"
    QUERY_BLOCKED_SEFAZ = "QUERY_BLOCKED_SEFAZ"
    QUERY_SENT = "QUERY_SENT"
    RESPONSE_137_NO_DOCS = "RESPONSE_137_NO_DOCS"
    RESPONSE_138_DOCS = "RESPONSE_138_DOCS"
    RESPONSE_589_INVALID_NSU = "RESPONSE_589_INVALID_NSU"
    RESPONSE_656_CONSUMO_INDEVIDO = "RESPONSE_656_CONSUMO_INDEVIDO"
    PARSE_ERROR = "PARSE_ERROR"
    STORAGE_ERROR = "STORAGE_ERROR"
    COMPLETED = "COMPLETED"
    ADMIN_RESET = "ADMIN_RESET"


@dataclass
class NsuStateSnapshot:
    """Normalized view of the persisted NSU state."""

    id: int | None
    company_cnpj: str | None
    mode: str
    sefaz_env: str | None
    last_nsu_consumed: str
    last_max_nsu_seen: str
    last_sync_at: datetime | None
    last_cstat: str | None
    last_message: str | None
    sefaz_blocked_until: datetime | None
    local_blocked_until: datetime | None
    nsu_no_docs_blocked_until: datetime | None
    sefaz_consumo_indevido_blocked_until: datetime | None
    state_updated_at: datetime | None
    last_error_code: str | None
    last_error_message: str | None
    last_sync_state: str | None
    nsu_inconsistent: bool

    def as_log_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "company_cnpj": self.company_cnpj,
            "mode": self.mode,
            "sefaz_env": self.sefaz_env,
            "last_nsu_consumed": self.last_nsu_consumed,
            "last_max_nsu_seen": self.last_max_nsu_seen,
            "last_sync_at": self.last_sync_at.isoformat() if self.last_sync_at else None,
            "last_cstat": self.last_cstat,
            "last_message": self.last_message,
            "sefaz_blocked_until": self.sefaz_blocked_until.isoformat() if self.sefaz_blocked_until else None,
            "local_blocked_until": self.local_blocked_until.isoformat() if self.local_blocked_until else None,
            "nsu_no_docs_blocked_until": (
                self.nsu_no_docs_blocked_until.isoformat() if self.nsu_no_docs_blocked_until else None
            ),
            "sefaz_consumo_indevido_blocked_until": (
                self.sefaz_consumo_indevido_blocked_until.isoformat()
                if self.sefaz_consumo_indevido_blocked_until
                else None
            ),
            "state_updated_at": self.state_updated_at.isoformat() if self.state_updated_at else None,
            "last_error_code": self.last_error_code,
            "last_error_message": self.last_error_message,
            "last_sync_state": self.last_sync_state,
            "nsu_inconsistent": self.nsu_inconsistent,
        }


class SyncService:
    """Orchestrates mock and real DF-e synchronization."""

    def __init__(self, db: Session):
        self.db = db
        self.cert_handler = CertificateHandler(settings)
        self.sefaz_client = SefazClient(config=settings, cert_handler_instance=self.cert_handler)

    def get_last_nsu(self) -> str:
        """Return the last valid NSU consumed by the integration."""
        return self.get_nsu_state_snapshot().last_nsu_consumed

    def get_nsu_state_snapshot(self) -> NsuStateSnapshot:
        """Return a normalized snapshot of the local NSU state."""
        app_state = self._get_or_create_app_state()
        return self._snapshot_from_model(app_state)

    def get_recent_real_requests(self, within_minutes: int | None = None) -> list[SyncLog]:
        """Return recent real sync attempts for the configured CNPJ."""
        window_minutes = within_minutes or settings.sefaz_window_minutes
        threshold = db_now() - timedelta(minutes=window_minutes)

        query = self.db.query(SyncLog).filter(
            SyncLog.mode == "REAL",
            or_(SyncLog.sefaz_env == settings.sefaz_env, SyncLog.sefaz_env.is_(None)),
            SyncLog.started_at >= threshold,
            SyncLog.status.in_(("em_progresso", "sucesso", "erro", "bloqueado")),
        )
        if settings.company_cnpj:
            query = query.filter(SyncLog.company_cnpj == settings.company_cnpj)

        return query.order_by(SyncLog.started_at.asc()).all()

    def get_real_request_snapshot(self) -> dict[str, Any]:
        """Build the local preventive limit snapshot for real requests."""
        if settings.use_mock_sefaz:
            return {
                "recent_real_requests": 0,
                "safe_requests_remaining": settings.sefaz_hard_block_threshold + 1,
                "should_warn": False,
                "should_block": False,
                "warning_message": None,
                "block_message": None,
                "next_safe_at": None,
                "minutes_until_relief": None,
                "window_minutes": settings.sefaz_window_minutes,
            }

        recent_logs = self.get_recent_real_requests()
        recent_count = len(recent_logs)
        next_safe_at: datetime | None = None
        minutes_until_relief: int | None = None

        if recent_logs:
            candidate = recent_logs[0].started_at + timedelta(minutes=settings.sefaz_window_minutes)
            if candidate > db_now():
                next_safe_at = candidate
                minutes_until_relief = self._minutes_until(candidate)

        safe_requests_remaining = max(0, (settings.sefaz_hard_block_threshold + 1) - recent_count)
        should_warn = recent_count >= settings.sefaz_warning_threshold
        should_block = recent_count >= settings.sefaz_hard_block_threshold

        warning_message = None
        if should_warn:
            warning_message = (
                f"Atencao: ja foram feitas {recent_count} consultas na ultima hora. "
                f"Restam {safe_requests_remaining} antes do bloqueio."
            )

        block_message = None
        if should_block:
            block_message = (
                "Para evitar bloqueio da SEFAZ, novas consultas so estarao disponiveis "
                f"em aproximadamente {minutes_until_relief or settings.sefaz_window_minutes} minuto(s)."
            )

        return {
            "recent_real_requests": recent_count,
            "safe_requests_remaining": safe_requests_remaining,
            "should_warn": should_warn,
            "should_block": should_block,
            "warning_message": warning_message,
            "block_message": block_message,
            "next_safe_at": next_safe_at,
            "minutes_until_relief": minutes_until_relief,
            "window_minutes": settings.sefaz_window_minutes,
        }

    def build_ui_safety_snapshot(self) -> dict[str, Any]:
        """Expose simple runtime guardrails for the home page."""
        real_snapshot = self.get_real_request_snapshot()
        state_snapshot = self.get_nsu_state_snapshot()
        sefaz_block_message, sefaz_blocked_until = self._real_sefaz_656_block(state_snapshot)
        no_docs_block_message, no_docs_blocked_until = self._real_sefaz_137_block(state_snapshot)
        local_block_message, local_blocked_until = self._local_nsu_block(state_snapshot)
        block_candidates = [
            (sefaz_block_message, sefaz_blocked_until),
            (no_docs_block_message, no_docs_blocked_until),
            (local_block_message, local_blocked_until),
        ]
        active_block = max(
            (candidate for candidate in block_candidates if candidate[0] and candidate[1]),
            key=lambda item: item[1],
            default=(None, None),
        )
        return {
            "mode": settings.runtime_mode(),
            "max_files_per_operation": settings.max_files_per_operation,
            "warning_threshold": settings.sefaz_warning_threshold,
            "hard_block_threshold": settings.sefaz_hard_block_threshold,
            "window_minutes": settings.sefaz_window_minutes,
            "real_max_period_days": settings.real_max_period_days,
            "real_nsu_retry_cooldown_minutes": settings.real_nsu_retry_cooldown_minutes,
            "recent_real_requests": real_snapshot["recent_real_requests"],
            "safe_requests_remaining": real_snapshot["safe_requests_remaining"],
            "warning_message": real_snapshot["warning_message"],
            "preventive_block_message": real_snapshot["block_message"],
            "next_safe_at": real_snapshot["next_safe_at"],
            "minutes_until_relief": real_snapshot["minutes_until_relief"],
            "sefaz_block_message": sefaz_block_message,
            "sefaz_blocked_until": sefaz_blocked_until,
            "no_docs_block_message": no_docs_block_message,
            "no_docs_blocked_until": no_docs_blocked_until,
            "local_nsu_block_message": local_block_message,
            "local_blocked_until": local_blocked_until,
            "active_block_message": active_block[0],
            "active_blocked_until": active_block[1],
            "nsu_state": state_snapshot.last_sync_state or RealSyncState.IDLE.value,
            "nsu_inconsistent": state_snapshot.nsu_inconsistent,
            "nsu_error_message": state_snapshot.last_error_message,
            "allow_admin_nsu_reset": settings.allow_admin_nsu_reset,
        }

    async def run_sync(self, filters: SyncRequest | None = None) -> SyncResponse:
        """Run a manual synchronization using the configured source."""
        if not SYNC_GUARD.acquire(blocking=False):
            logger.warning("Nova sincronizacao rejeitada porque outra execucao ainda esta em andamento")
            return self._build_sync_response(
                success=False,
                message="Ja existe uma sincronizacao em andamento",
                documents_found=0,
                documents_saved=0,
                error_details="RATE_LIMIT_LOCAL",
                alert_level="error",
                sync_state=RealSyncState.QUERY_BLOCKED_LOCAL.value,
            )

        normalized_filters = self._normalize_filters(filters or SyncRequest())
        preflight_estimate = 0
        real_snapshot: dict[str, Any] = {
            "recent_real_requests": 0,
            "safe_requests_remaining": settings.sefaz_hard_block_threshold + 1,
            "next_safe_at": None,
            "warning_message": None,
        }
        state_before = NsuStateSnapshot(
            id=None,
            company_cnpj=settings.company_cnpj or None,
            mode=settings.runtime_mode(),
            sefaz_env=settings.sefaz_env,
            last_nsu_consumed="000000000000000",
            last_max_nsu_seen="000000000000000",
            last_sync_at=None,
            last_cstat=None,
            last_message=None,
            sefaz_blocked_until=None,
            local_blocked_until=None,
            nsu_no_docs_blocked_until=None,
            sefaz_consumo_indevido_blocked_until=None,
            state_updated_at=None,
            last_error_code=None,
            last_error_message=None,
            last_sync_state=RealSyncState.IDLE.value,
            nsu_inconsistent=False,
        )
        warning_messages: list[str] = []
        sync_log: SyncLog | None = None

        try:
            preflight_estimate = self._estimate_requested_files(normalized_filters)
            real_snapshot = self.get_real_request_snapshot()
            state_before = self.get_nsu_state_snapshot()
            warning_messages = [real_snapshot["warning_message"]] if real_snapshot.get("warning_message") else []
            logger.info("=" * 72)
            logger.info("Sincronizacao iniciada em modo %s", settings.runtime_mode())
            logger.info(
                "Ambiente ativo=%s cnpj=%s endpoint=%s",
                settings.sefaz_env.upper(),
                settings.company_cnpj or "nao informado",
                self.sefaz_client.endpoint,
            )
            logger.info("Estado NSU antes da consulta: %s", state_before.as_log_dict())
            logger.info("Filtros recebidos: %s", normalized_filters.model_dump())
            logger.info("Estimativa inicial de arquivos: %s", preflight_estimate)
            logger.info(
                "Consultas reais recentes: %s na janela de %s minuto(s)",
                real_snapshot["recent_real_requests"],
                settings.sefaz_window_minutes,
            )

            validation_error = self._validate_filter_request(normalized_filters, preflight_estimate, real_snapshot)
            if validation_error:
                return validation_error

            family_validation = self._validate_real_family_support(normalized_filters, real_snapshot, preflight_estimate)
            if family_validation:
                return family_validation

            info_notes = self._build_mode_notes(normalized_filters)
            request_nsu = state_before.last_nsu_consumed
            active_state = RealSyncState.IDLE

            if not settings.use_mock_sefaz:
                sefaz_block_message, sefaz_blocked_until = self._real_sefaz_656_block(state_before)
                if sefaz_block_message:
                    active_state = RealSyncState.QUERY_BLOCKED_SEFAZ
                    logger.warning("Bloqueio SEFAZ ativo ate %s", sefaz_blocked_until)
                    sync_log = self._create_sync_log(
                        status="bloqueado",
                        message=sefaz_block_message,
                        filters=normalized_filters,
                        state_before=state_before,
                        sync_state=active_state.value,
                        requested_nsu=request_nsu,
                    )
                    self._finalize_sync_log(
                        sync_log,
                        status="bloqueado",
                        message=sefaz_block_message,
                        error_details="SEFAZ_BLOCKED",
                        sync_state=active_state.value,
                        requested_nsu=request_nsu,
                        state_after=state_before,
                    )
                    return self._build_sync_response(
                        success=False,
                        message=sefaz_block_message,
                        documents_found=0,
                        documents_saved=0,
                        error_details="SEFAZ_BLOCKED",
                        blocked_until=sefaz_blocked_until,
                        estimated_files=preflight_estimate,
                        recent_real_requests=real_snapshot["recent_real_requests"],
                        safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                        next_safe_at=real_snapshot["next_safe_at"],
                        alert_level="error",
                        warnings=warning_messages,
                        sync_state=active_state.value,
                    )

                if real_snapshot["should_warn"]:
                    logger.warning("Aviso preventivo de consultas reais: %s", real_snapshot["warning_message"])

                if real_snapshot["should_block"]:
                    active_state = RealSyncState.QUERY_BLOCKED_SEFAZ
                    logger.warning(
                        "Bloqueio preventivo aplicado antes da consulta real. Proxima liberacao estimada em %s",
                        real_snapshot["next_safe_at"],
                    )
                    sync_log = self._create_sync_log(
                        status="bloqueado",
                        message=real_snapshot["block_message"],
                        filters=normalized_filters,
                        state_before=state_before,
                        sync_state=active_state.value,
                        requested_nsu=request_nsu,
                    )
                    self._finalize_sync_log(
                        sync_log,
                        status="bloqueado",
                        message=real_snapshot["block_message"] or "Bloqueio preventivo local",
                        error_details="PREVENTIVE_REAL_REQUEST_BLOCK",
                        sync_state=active_state.value,
                        requested_nsu=request_nsu,
                        state_after=state_before,
                    )
                    return self._build_sync_response(
                        success=False,
                        message=real_snapshot["block_message"] or "Bloqueio preventivo local",
                        documents_found=0,
                        documents_saved=0,
                        error_details="PREVENTIVE_REAL_REQUEST_BLOCK",
                        blocked_until=real_snapshot["next_safe_at"],
                        next_safe_at=real_snapshot["next_safe_at"],
                        estimated_files=preflight_estimate,
                        recent_real_requests=real_snapshot["recent_real_requests"],
                        safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                        alert_level="error",
                        warnings=warning_messages,
                        sync_state=active_state.value,
                    )

                no_docs_block_message, no_docs_blocked_until = self._real_sefaz_137_block(state_before)
                if no_docs_block_message:
                    active_state = RealSyncState.RESPONSE_137_NO_DOCS
                    logger.warning("Bloqueio obrigatorio apos cStat 137 ativo ate %s", no_docs_blocked_until)
                    sync_log = self._create_sync_log(
                        status="bloqueado",
                        message=no_docs_block_message,
                        filters=normalized_filters,
                        state_before=state_before,
                        sync_state=active_state.value,
                        requested_nsu=request_nsu,
                    )
                    self._finalize_sync_log(
                        sync_log,
                        status="bloqueado",
                        message=no_docs_block_message,
                        error_details="SEFAZ_137_WAIT_REQUIRED",
                        sync_state=active_state.value,
                        requested_nsu=request_nsu,
                        state_after=state_before,
                    )
                    return self._build_sync_response(
                        success=False,
                        message=no_docs_block_message,
                        documents_found=0,
                        documents_saved=0,
                        error_details="SEFAZ_137_WAIT_REQUIRED",
                        blocked_until=no_docs_blocked_until,
                        estimated_files=preflight_estimate,
                        recent_real_requests=real_snapshot["recent_real_requests"],
                        safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                        next_safe_at=real_snapshot["next_safe_at"],
                        alert_level="error",
                        warnings=warning_messages,
                        sync_state=active_state.value,
                    )

                if not normalized_filters.access_key:
                    readiness = self._evaluate_real_query_readiness(state_before)
                    if not readiness["allowed"]:
                        active_state = RealSyncState(readiness["sync_state"])
                        state_after = readiness["state_after"] or state_before
                        sync_log = self._create_sync_log(
                            status="bloqueado",
                            message=readiness["message"],
                            filters=normalized_filters,
                            state_before=state_before,
                            sync_state=active_state.value,
                            requested_nsu=request_nsu,
                        )
                        self._finalize_sync_log(
                            sync_log,
                            status="bloqueado",
                            message=readiness["message"],
                            error_details=readiness["error_details"],
                            sync_state=active_state.value,
                            requested_nsu=request_nsu,
                            state_after=state_after,
                        )
                        return self._build_sync_response(
                            success=False,
                            message=readiness["message"],
                            documents_found=0,
                            documents_saved=0,
                            error_details=readiness["error_details"],
                            blocked_until=readiness["blocked_until"],
                            estimated_files=preflight_estimate,
                            recent_real_requests=real_snapshot["recent_real_requests"],
                            safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                            next_safe_at=real_snapshot["next_safe_at"],
                            alert_level="error",
                            warnings=warning_messages,
                            sync_state=active_state.value,
                        )

                certificate_status = self.cert_handler.validate()
                active_state = RealSyncState.CERT_VALIDATED
                logger.info(
                    "cert_status=%s cert_expires=%s",
                    certificate_status.get("status"),
                    certificate_status.get("valid_to"),
                )
                if not certificate_status["ok"]:
                    sync_log = self._create_sync_log(
                        status="erro",
                        message=certificate_status["message"],
                        filters=normalized_filters,
                        state_before=state_before,
                        sync_state=active_state.value,
                        requested_nsu=request_nsu,
                    )
                    self._finalize_sync_log(
                        sync_log,
                        status="erro",
                        message=certificate_status["message"],
                        error_details=certificate_status["message"],
                        sync_state=active_state.value,
                        requested_nsu=request_nsu,
                        state_after=state_before,
                    )
                    return self._build_sync_response(
                        success=False,
                        message=certificate_status["message"],
                        documents_found=0,
                        documents_saved=0,
                        error_details=certificate_status["status"],
                        estimated_files=preflight_estimate,
                        recent_real_requests=real_snapshot["recent_real_requests"],
                        safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                        next_safe_at=real_snapshot["next_safe_at"],
                        alert_level="error",
                        warnings=warning_messages,
                        sync_state=active_state.value,
                    )

            if normalized_filters.access_key:
                return await self._run_access_key_sync(
                    filters=normalized_filters,
                    preflight_estimate=preflight_estimate,
                    real_snapshot=real_snapshot,
                    state_before=state_before,
                    warning_messages=warning_messages,
                    info_notes=info_notes,
                )

            sync_log = self._create_sync_log(
                filters=normalized_filters,
                state_before=state_before,
                sync_state=RealSyncState.READY_TO_QUERY.value,
                requested_nsu=request_nsu,
            )

            self._set_sync_log_query_metadata(
                sync_log,
                sync_state=RealSyncState.QUERY_SENT.value,
                requested_nsu=request_nsu,
            )

            parsed_response = await self._query_distribution(request_nsu)
            documents = parsed_response.get("documentos", [])
            cstat = str(parsed_response.get("cstat") or "000")
            xmotivo = parsed_response.get("xmotivo") or "Sem mensagem"
            response_ult_nsu = self._normalize_nsu(parsed_response.get("ultNSU"), fallback=request_nsu)
            response_max_nsu = self._normalize_nsu(parsed_response.get("maxNSU"), fallback=response_ult_nsu)

            logger.info(
                "Resposta distribuicao endpoint=%s cStat=%s xMotivo=%s ultNSU=%s maxNSU=%s docZip=%s",
                self.sefaz_client.endpoint,
                cstat,
                xmotivo,
                response_ult_nsu,
                response_max_nsu,
                len(documents),
            )

            response_validation = self._validate_response_nsu(
                request_nsu=request_nsu,
                response_ult_nsu=response_ult_nsu,
                response_max_nsu=response_max_nsu,
                cstat=cstat,
            )
            if response_validation:
                active_state = RealSyncState(response_validation["sync_state"])
                if response_validation["mark_inconsistent"]:
                    logger.error(
                        "Inconsistencia de NSU detectada. enviado=%s max_conhecido=%s retorno_ult=%s retorno_max=%s cStat=%s",
                        request_nsu,
                        state_before.last_max_nsu_seen,
                        response_ult_nsu,
                        response_max_nsu,
                        cstat,
                    )
                else:
                    logger.error("Resposta NSU invalida da SEFAZ/mock: %s", response_validation["message"])

                state_after = self._persist_app_state(
                    last_nsu_consumed=state_before.last_nsu_consumed,
                    last_max_nsu_seen=self._max_nsu(state_before.last_max_nsu_seen, response_max_nsu),
                    last_cstat=cstat,
                    last_message=response_validation["message"],
                    last_error_code=response_validation["error_details"],
                    last_error_message=response_validation["message"],
                    last_sync_state=active_state.value,
                    nsu_inconsistent=response_validation["mark_inconsistent"],
                    local_blocked_until=None,
                )
                self._finalize_sync_log(
                    sync_log,
                    status="erro",
                    message=response_validation["message"],
                    cstat=cstat,
                    documents_found=0,
                    documents_saved=0,
                    documents_seen=len(documents),
                    error_details=response_validation["error_details"],
                    sync_state=active_state.value,
                    requested_nsu=request_nsu,
                    response_ult_nsu=response_ult_nsu,
                    response_max_nsu=response_max_nsu,
                    state_after=state_after,
                )
                return self._build_sync_response(
                    success=False,
                    message=response_validation["user_message"],
                    documents_found=0,
                    documents_saved=0,
                    cstat=cstat,
                    next_nsu=request_nsu,
                    error_details=response_validation["error_details"],
                    estimated_files=preflight_estimate,
                    recent_real_requests=real_snapshot["recent_real_requests"],
                    safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                    next_safe_at=real_snapshot["next_safe_at"],
                    alert_level="error",
                    warnings=warning_messages,
                    sync_state=active_state.value,
                )

            if cstat == "656":
                active_state = RealSyncState.RESPONSE_656_CONSUMO_INDEVIDO
                blocked_until = db_now() + timedelta(hours=1)
                block_message = (
                    "A SEFAZ bloqueou novas consultas ao NFeDistribuicaoDFe por 1 hora por consumo indevido. "
                    "Isso pode acontecer ate na segunda tentativa depois de um retorno 137. "
                    f"Tente novamente apos {self._format_local_clock(blocked_until)}."
                )
                logger.warning("SEFAZ retornou consumo indevido 656. Bloqueio local ate %s", blocked_until)
                state_after = self._persist_app_state(
                    last_nsu_consumed=state_before.last_nsu_consumed,
                    last_max_nsu_seen=self._max_nsu(state_before.last_max_nsu_seen, response_max_nsu),
                    last_cstat=cstat,
                    last_message=block_message,
                    sefaz_consumo_indevido_blocked_until=blocked_until,
                    nsu_no_docs_blocked_until=state_before.nsu_no_docs_blocked_until,
                    local_blocked_until=None,
                    last_error_code="SEFAZ_656",
                    last_error_message=xmotivo,
                    last_sync_state=active_state.value,
                    nsu_inconsistent=False,
                )
                self._finalize_sync_log(
                    sync_log,
                    status="bloqueado",
                    message=block_message,
                    cstat=cstat,
                    documents_found=0,
                    documents_saved=0,
                    documents_seen=len(documents),
                    error_details=xmotivo,
                    sync_state=active_state.value,
                    requested_nsu=request_nsu,
                    response_ult_nsu=response_ult_nsu,
                    response_max_nsu=response_max_nsu,
                    state_after=state_after,
                )
                return self._build_sync_response(
                    success=False,
                    message=block_message,
                    documents_found=0,
                    documents_saved=0,
                    cstat=cstat,
                    next_nsu=request_nsu,
                    error_details=xmotivo,
                    blocked_until=blocked_until,
                    estimated_files=preflight_estimate,
                    recent_real_requests=real_snapshot["recent_real_requests"],
                    safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                    next_safe_at=real_snapshot["next_safe_at"],
                    alert_level="error",
                    warnings=warning_messages,
                    sync_state=active_state.value,
                )

            if cstat == "589":
                active_state = RealSyncState.RESPONSE_589_INVALID_NSU
                logger.error(
                    "cStat 589 detectado. enviado=%s max_conhecido=%s retorno_ult=%s retorno_max=%s",
                    request_nsu,
                    state_before.last_max_nsu_seen,
                    response_ult_nsu,
                    response_max_nsu,
                )
                state_after = self._persist_app_state(
                    last_nsu_consumed=state_before.last_nsu_consumed,
                    last_max_nsu_seen=self._max_nsu(state_before.last_max_nsu_seen, response_max_nsu),
                    last_cstat=cstat,
                    last_message="O estado interno do NSU ficou inconsistente com a SEFAZ.",
                    last_error_code="SEFAZ_589_INVALID_NSU",
                    last_error_message=xmotivo,
                    last_sync_state=active_state.value,
                    nsu_inconsistent=True,
                    local_blocked_until=None,
                )
                self._finalize_sync_log(
                    sync_log,
                    status="erro",
                    message="O estado interno do NSU ficou inconsistente com a SEFAZ.",
                    cstat=cstat,
                    documents_found=0,
                    documents_saved=0,
                    documents_seen=len(documents),
                    error_details=xmotivo,
                    sync_state=active_state.value,
                    requested_nsu=request_nsu,
                    response_ult_nsu=response_ult_nsu,
                    response_max_nsu=response_max_nsu,
                    state_after=state_after,
                )
                return self._build_sync_response(
                    success=False,
                    message="O estado interno do NSU ficou inconsistente com a SEFAZ. A sincronizacao real foi interrompida por seguranca.",
                    documents_found=0,
                    documents_saved=0,
                    cstat=cstat,
                    next_nsu=request_nsu,
                    error_details=xmotivo,
                    estimated_files=preflight_estimate,
                    recent_real_requests=real_snapshot["recent_real_requests"],
                    safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                    next_safe_at=real_snapshot["next_safe_at"],
                    alert_level="error",
                    warnings=warning_messages,
                    sync_state=active_state.value,
                )

            if cstat not in {"137", "138"}:
                active_state = RealSyncState.PARSE_ERROR
                logger.error("SEFAZ retornou status nao tratado: %s - %s", cstat, xmotivo)
                state_after = self._persist_app_state(
                    last_nsu_consumed=state_before.last_nsu_consumed,
                    last_max_nsu_seen=self._max_nsu(state_before.last_max_nsu_seen, response_max_nsu),
                    last_cstat=cstat,
                    last_message=xmotivo,
                    last_error_code=f"UNHANDLED_CSTAT_{cstat}",
                    last_error_message=xmotivo,
                    last_sync_state=active_state.value,
                    nsu_inconsistent=False,
                    local_blocked_until=None,
                )
                self._finalize_sync_log(
                    sync_log,
                    status="erro",
                    message=xmotivo,
                    cstat=cstat,
                    documents_found=0,
                    documents_saved=0,
                    documents_seen=len(documents),
                    error_details=xmotivo,
                    sync_state=active_state.value,
                    requested_nsu=request_nsu,
                    response_ult_nsu=response_ult_nsu,
                    response_max_nsu=response_max_nsu,
                    state_after=state_after,
                )
                return self._build_sync_response(
                    success=False,
                    message=f"SEFAZ retornou cStat {cstat}: {xmotivo}",
                    documents_found=0,
                    documents_saved=0,
                    cstat=cstat,
                    next_nsu=request_nsu,
                    error_details=xmotivo,
                    estimated_files=preflight_estimate,
                    recent_real_requests=real_snapshot["recent_real_requests"],
                    safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                    next_safe_at=real_snapshot["next_safe_at"],
                    alert_level="error",
                    warnings=warning_messages,
                    sync_state=active_state.value,
                )

            filtered_documents = self._apply_sync_filters(documents, normalized_filters)
            predicted_files = self._estimate_files_from_documents(filtered_documents, normalized_filters)
            logger.info("Quantidade apos filtros de download: %s", len(filtered_documents))
            logger.info("Estimativa final de arquivos apos consulta: %s", predicted_files)

            if predicted_files > settings.max_files_per_operation:
                active_state = RealSyncState.QUERY_BLOCKED_LOCAL
                block_message = (
                    f"Essa operacao excede o limite de {settings.max_files_per_operation} arquivos. "
                    "Refine os filtros."
                )
                logger.warning(
                    "Bloqueio por volume interno aplicado. arquivos_previstos=%s limite=%s",
                    predicted_files,
                    settings.max_files_per_operation,
                )
                state_after = self._persist_app_state(
                    last_nsu_consumed=state_before.last_nsu_consumed,
                    last_max_nsu_seen=self._max_nsu(state_before.last_max_nsu_seen, response_max_nsu),
                    last_cstat=cstat,
                    last_message=block_message,
                    last_error_code="MAX_FILES_PER_OPERATION",
                    last_error_message=block_message,
                    last_sync_state=active_state.value,
                    nsu_inconsistent=False,
                    nsu_no_docs_blocked_until=state_before.nsu_no_docs_blocked_until,
                    sefaz_consumo_indevido_blocked_until=state_before.sefaz_consumo_indevido_blocked_until,
                    local_blocked_until=None,
                )
                self._finalize_sync_log(
                    sync_log,
                    status="bloqueado",
                    message=block_message,
                    cstat=cstat,
                    documents_found=len(filtered_documents),
                    documents_saved=0,
                    documents_seen=len(documents),
                    error_details="MAX_FILES_PER_OPERATION",
                    sync_state=active_state.value,
                    requested_nsu=request_nsu,
                    response_ult_nsu=response_ult_nsu,
                    response_max_nsu=response_max_nsu,
                    state_after=state_after,
                )
                return self._build_sync_response(
                    success=False,
                    message=block_message,
                    documents_found=len(filtered_documents),
                    documents_saved=0,
                    cstat=cstat,
                    next_nsu=request_nsu,
                    error_details="MAX_FILES_PER_OPERATION",
                    estimated_files=predicted_files,
                    recent_real_requests=real_snapshot["recent_real_requests"],
                    safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                    next_safe_at=real_snapshot["next_safe_at"],
                    alert_level="error",
                    documents_failed=0,
                    storage_path=str(settings.get_storage_base_path()),
                    warnings=warning_messages,
                    sync_state=active_state.value,
                )

            saved_count, skipped_count, error_count, saved_paths = self._persist_documents(filtered_documents, normalized_filters)

            if error_count:
                active_state = RealSyncState.STORAGE_ERROR
                logger.error(
                    "Persistencia parcial detectada. documentos_filtrados=%s salvos=%s erros=%s",
                    len(filtered_documents),
                    saved_count,
                    error_count,
                )
                state_after = self._persist_app_state(
                    last_nsu_consumed=state_before.last_nsu_consumed,
                    last_max_nsu_seen=self._max_nsu(state_before.last_max_nsu_seen, response_max_nsu),
                    last_cstat=cstat,
                    last_message="Falha ao persistir todos os documentos retornados.",
                    last_error_code="STORAGE_ERROR",
                    last_error_message=f"{error_count} erro(s) durante a persistencia",
                    last_sync_state=active_state.value,
                    nsu_inconsistent=False,
                    nsu_no_docs_blocked_until=state_before.nsu_no_docs_blocked_until,
                    sefaz_consumo_indevido_blocked_until=state_before.sefaz_consumo_indevido_blocked_until,
                    local_blocked_until=None,
                )
                self._finalize_sync_log(
                    sync_log,
                    status="erro",
                    message="Falha ao persistir todos os documentos retornados.",
                    cstat=cstat,
                    documents_found=len(filtered_documents),
                    documents_saved=saved_count,
                    documents_seen=len(documents),
                    error_details=f"{error_count} erro(s) durante a persistencia",
                    sync_state=active_state.value,
                    requested_nsu=request_nsu,
                    response_ult_nsu=response_ult_nsu,
                    response_max_nsu=response_max_nsu,
                    state_after=state_after,
                )
                return self._build_sync_response(
                    success=False,
                    message="A sincronizacao foi interrompida porque nem todos os documentos puderam ser salvos com seguranca.",
                    documents_found=len(filtered_documents),
                    documents_saved=saved_count,
                    cstat=cstat,
                    next_nsu=request_nsu,
                    error_details="STORAGE_ERROR",
                    estimated_files=predicted_files,
                    recent_real_requests=real_snapshot["recent_real_requests"],
                    safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                    next_safe_at=real_snapshot["next_safe_at"],
                    alert_level="error",
                    documents_failed=error_count,
                    storage_path=str(settings.get_storage_base_path()),
                    warnings=warning_messages,
                    sync_state=active_state.value,
                )

            active_state = RealSyncState.RESPONSE_137_NO_DOCS if cstat == "137" else RealSyncState.RESPONSE_138_DOCS
            no_docs_block_until = self._next_no_docs_retry_at(cstat)
            next_local_block = self._next_local_retry_at(response_ult_nsu, response_max_nsu, cstat)
            state_after = self._persist_app_state(
                last_nsu_consumed=response_ult_nsu,
                last_max_nsu_seen=response_max_nsu,
                last_cstat=cstat,
                last_message=xmotivo,
                nsu_no_docs_blocked_until=no_docs_block_until,
                sefaz_consumo_indevido_blocked_until=None,
                local_blocked_until=next_local_block,
                last_error_code=None,
                last_error_message=None,
                last_sync_state=active_state.value,
                nsu_inconsistent=False,
                last_sync_at=db_now(),
            )

            final_message = self._build_final_message(
                cstat=cstat,
                source_count=len(documents),
                filtered_count=len(filtered_documents),
                saved_count=saved_count,
                skipped_count=skipped_count,
                no_docs_blocked_until=no_docs_block_until,
                notes=info_notes,
            )

            state_after = self._persist_app_state(
                last_nsu_consumed=response_ult_nsu,
                last_max_nsu_seen=response_max_nsu,
                last_cstat=cstat,
                last_message=final_message,
                nsu_no_docs_blocked_until=no_docs_block_until,
                sefaz_consumo_indevido_blocked_until=None,
                local_blocked_until=next_local_block,
                last_error_code=None,
                last_error_message=None,
                last_sync_state=active_state.value,
                nsu_inconsistent=False,
                last_sync_at=db_now(),
            )
            self._finalize_sync_log(
                sync_log,
                status="sucesso",
                message=final_message,
                cstat=cstat,
                documents_found=len(filtered_documents),
                documents_saved=saved_count,
                documents_seen=len(documents),
                sync_state=active_state.value,
                requested_nsu=request_nsu,
                response_ult_nsu=response_ult_nsu,
                response_max_nsu=response_max_nsu,
                state_after=state_after,
            )

            logger.info("Estado NSU salvo apos resposta: %s", state_after.as_log_dict())
            logger.info(
                "Sincronizacao concluida: retornados=%s filtrados=%s salvos=%s ignorados=%s erros=%s",
                len(documents),
                len(filtered_documents),
                saved_count,
                skipped_count,
                error_count,
            )

            return self._build_sync_response(
                success=True,
                message=final_message,
                documents_found=len(filtered_documents),
                documents_saved=saved_count,
                cstat=cstat,
                next_nsu=response_ult_nsu,
                blocked_until=no_docs_block_until,
                estimated_files=predicted_files,
                recent_real_requests=real_snapshot["recent_real_requests"],
                safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                next_safe_at=real_snapshot["next_safe_at"],
                alert_level="warning" if warning_messages else "success",
                documents_failed=0,
                storage_path=str(settings.get_storage_base_path()),
                warnings=warning_messages,
                sync_state=active_state.value,
            )

        except Exception as exc:
            self.db.rollback()
            logger.error("Erro durante sincronizacao: %s", exc, exc_info=True)

            if sync_log is None:
                sync_log = self._create_sync_log(
                    filters=normalized_filters,
                    state_before=state_before,
                    sync_state=RealSyncState.PARSE_ERROR.value,
                    requested_nsu=state_before.last_nsu_consumed,
                )
            self._finalize_sync_log(
                sync_log,
                status="erro",
                message="Erro durante sincronizacao",
                error_details=str(exc),
                sync_state=RealSyncState.PARSE_ERROR.value,
                requested_nsu=state_before.last_nsu_consumed,
                state_after=state_before,
            )

            return self._build_sync_response(
                success=False,
                message="Erro durante sincronizacao",
                documents_found=0,
                documents_saved=0,
                error_details=str(exc),
                estimated_files=preflight_estimate,
                recent_real_requests=real_snapshot["recent_real_requests"],
                safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                next_safe_at=real_snapshot["next_safe_at"],
                alert_level="error",
                documents_failed=0,
                storage_path=str(settings.get_storage_base_path()),
                warnings=warning_messages,
                sync_state=RealSyncState.PARSE_ERROR.value,
            )

        finally:
            self.cert_handler.cleanup()
            SYNC_GUARD.release()

    def reset_nsu_state(self, payload: NsuResetRequest) -> NsuResetResponse:
        """Reset the NSU state only through an explicit administrative action."""
        snapshot_before = self.get_nsu_state_snapshot()

        if not settings.allow_admin_nsu_reset:
            return NsuResetResponse(
                success=False,
                message="A recuperacao administrativa de NSU esta desabilitada por configuracao.",
                current_nsu=snapshot_before.last_nsu_consumed,
                max_nsu=snapshot_before.last_max_nsu_seen,
                sync_state=snapshot_before.last_sync_state,
            )

        if not payload.confirm:
            return NsuResetResponse(
                success=False,
                message="Confirme a recuperacao manual antes de resetar o NSU.",
                current_nsu=snapshot_before.last_nsu_consumed,
                max_nsu=snapshot_before.last_max_nsu_seen,
                sync_state=snapshot_before.last_sync_state,
            )

        target_nsu = self._normalize_nsu(payload.target_nsu, strict=True)
        reason = (payload.reason or "").strip() or "Recuperacao manual do estado NSU"
        logger.warning(
            "Reset administrativo de NSU solicitado. motivo=%s estado_antes=%s target_nsu=%s",
            reason,
            snapshot_before.as_log_dict(),
            target_nsu,
        )

        state_after = self._persist_app_state(
            last_nsu_consumed=target_nsu,
            last_max_nsu_seen=target_nsu,
            last_message="Estado NSU resetado manualmente. Use esta acao apenas apos validacao manual.",
            last_error_code=None,
            last_error_message=None,
            last_sync_state=RealSyncState.ADMIN_RESET.value,
            nsu_inconsistent=False,
            sefaz_consumo_indevido_blocked_until=None,
            nsu_no_docs_blocked_until=None,
            local_blocked_until=None,
        )

        sync_log = self._create_sync_log(
            status="sucesso",
            message="Reset administrativo de NSU executado.",
            sync_state=RealSyncState.ADMIN_RESET.value,
            requested_nsu=target_nsu,
            state_before=snapshot_before,
        )
        self._finalize_sync_log(
            sync_log,
            status="sucesso",
            message=f"Reset administrativo de NSU executado. Motivo: {reason}",
            sync_state=RealSyncState.ADMIN_RESET.value,
            requested_nsu=target_nsu,
            response_ult_nsu=target_nsu,
            response_max_nsu=target_nsu,
            state_after=state_after,
        )

        return NsuResetResponse(
            success=True,
            message="Estado NSU resetado manualmente. Use esta acao apenas quando houver inconsistencia confirmada.",
            current_nsu=state_after.last_nsu_consumed,
            max_nsu=state_after.last_max_nsu_seen,
            sync_state=state_after.last_sync_state,
        )

    async def _run_access_key_sync(
        self,
        *,
        filters: SyncRequest,
        preflight_estimate: int,
        real_snapshot: dict[str, Any],
        state_before: NsuStateSnapshot,
        warning_messages: list[str],
        info_notes: list[str],
    ) -> SyncResponse:
        """Run the direct consChNFe flow without touching the incremental NSU cursor."""
        access_key = filters.access_key or ""
        logger.info("Fluxo direto por chave ativado: %s", access_key)

        sync_log = self._create_sync_log(
            filters=filters,
            state_before=state_before,
            sync_state=RealSyncState.READY_TO_QUERY.value,
            requested_nsu=None,
        )
        self._set_sync_log_query_metadata(
            sync_log,
            sync_state=RealSyncState.QUERY_SENT.value,
            requested_nsu=None,
        )

        parsed_response = await self._query_access_key(access_key)
        documents = parsed_response.get("documentos", [])
        cstat = str(parsed_response.get("cstat") or "000")
        xmotivo = parsed_response.get("xmotivo") or "Sem mensagem"

        logger.info(
            "Resposta consulta por chave endpoint=%s cStat=%s xMotivo=%s docZip=%s chave=%s",
            self.sefaz_client.endpoint,
            cstat,
            xmotivo,
            len(documents),
            access_key,
        )

        if cstat not in {"137", "138"}:
            self._finalize_sync_log(
                sync_log,
                status="erro",
                message=xmotivo,
                cstat=cstat,
                documents_found=0,
                documents_saved=0,
                documents_seen=len(documents),
                error_details=xmotivo,
                sync_state=RealSyncState.PARSE_ERROR.value,
                requested_nsu=None,
                state_after=state_before,
            )
            return self._build_sync_response(
                success=False,
                message=f"SEFAZ retornou cStat {cstat}: {xmotivo}",
                documents_found=0,
                documents_saved=0,
                cstat=cstat,
                error_details=xmotivo,
                estimated_files=preflight_estimate,
                recent_real_requests=real_snapshot["recent_real_requests"],
                safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                next_safe_at=real_snapshot["next_safe_at"],
                alert_level="error",
                warnings=warning_messages,
                sync_state=RealSyncState.PARSE_ERROR.value,
            )

        filtered_documents = self._apply_sync_filters(documents, filters)
        predicted_files = self._estimate_files_from_documents(filtered_documents, filters)
        logger.info("Quantidade apos consChNFe e filtros: %s", len(filtered_documents))
        logger.info("Estimativa final de arquivos apos consChNFe: %s", predicted_files)

        if predicted_files > settings.max_files_per_operation:
            block_message = (
                f"Essa operacao excede o limite de {settings.max_files_per_operation} arquivos. "
                "Refine os filtros."
            )
            self._finalize_sync_log(
                sync_log,
                status="bloqueado",
                message=block_message,
                cstat=cstat,
                documents_found=len(filtered_documents),
                documents_saved=0,
                documents_seen=len(documents),
                error_details="MAX_FILES_PER_OPERATION",
                sync_state=RealSyncState.QUERY_BLOCKED_LOCAL.value,
                requested_nsu=None,
                state_after=state_before,
            )
            return self._build_sync_response(
                success=False,
                message=block_message,
                documents_found=len(filtered_documents),
                documents_saved=0,
                cstat=cstat,
                error_details="MAX_FILES_PER_OPERATION",
                estimated_files=predicted_files,
                recent_real_requests=real_snapshot["recent_real_requests"],
                safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                next_safe_at=real_snapshot["next_safe_at"],
                alert_level="error",
                documents_failed=0,
                storage_path=str(settings.get_storage_base_path()),
                warnings=warning_messages,
                sync_state=RealSyncState.QUERY_BLOCKED_LOCAL.value,
            )

        saved_count, skipped_count, error_count, saved_paths = self._persist_documents(filtered_documents, filters)

        if error_count:
            self._finalize_sync_log(
                sync_log,
                status="erro",
                message="Falha ao persistir todos os documentos retornados.",
                cstat=cstat,
                documents_found=len(filtered_documents),
                documents_saved=saved_count,
                documents_seen=len(documents),
                error_details=f"{error_count} erro(s) durante a persistencia",
                sync_state=RealSyncState.STORAGE_ERROR.value,
                requested_nsu=None,
                state_after=state_before,
            )
            return self._build_sync_response(
                success=False,
                message="A consulta por chave foi interrompida porque nem todos os documentos puderam ser salvos com seguranca.",
                documents_found=len(filtered_documents),
                documents_saved=saved_count,
                cstat=cstat,
                error_details="STORAGE_ERROR",
                estimated_files=predicted_files,
                recent_real_requests=real_snapshot["recent_real_requests"],
                safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                next_safe_at=real_snapshot["next_safe_at"],
                alert_level="error",
                documents_failed=error_count,
                storage_path=str(settings.get_storage_base_path()),
                warnings=warning_messages,
                sync_state=RealSyncState.STORAGE_ERROR.value,
            )

        final_message = self._build_access_key_final_message(
            cstat=cstat,
            filtered_count=len(filtered_documents),
            saved_count=saved_count,
            skipped_count=skipped_count,
            access_key=access_key,
            notes=info_notes,
            saved_paths=saved_paths,
        )
        final_state = RealSyncState.RESPONSE_137_NO_DOCS.value if cstat == "137" else RealSyncState.RESPONSE_138_DOCS.value
        blocked_until = db_now() + timedelta(hours=1) if cstat == "137" else None
        self._finalize_sync_log(
            sync_log,
            status="sucesso",
            message=final_message,
            cstat=cstat,
            documents_found=len(filtered_documents),
            documents_saved=saved_count,
            documents_seen=len(documents),
            sync_state=final_state,
            requested_nsu=None,
            state_after=state_before,
        )

        return self._build_sync_response(
            success=True,
            message=final_message,
            documents_found=len(filtered_documents),
            documents_saved=saved_count,
            cstat=cstat,
            blocked_until=blocked_until,
            estimated_files=predicted_files,
            recent_real_requests=real_snapshot["recent_real_requests"],
            safe_requests_remaining=real_snapshot["safe_requests_remaining"],
            next_safe_at=real_snapshot["next_safe_at"],
            alert_level="warning" if warning_messages else "success",
            documents_failed=0,
            storage_path=str(settings.get_storage_base_path()),
            warnings=warning_messages,
            sync_state=final_state,
        )

    def _create_sync_log(
        self,
        status: str = "em_progresso",
        message: str | None = None,
        filters: SyncRequest | None = None,
        state_before: NsuStateSnapshot | None = None,
        sync_state: str | None = None,
        requested_nsu: str | None = None,
    ) -> SyncLog:
        """Create the execution log entry."""
        sync_log = SyncLog(
            started_at=db_now(),
            finished_at=None if status == "em_progresso" else db_now(),
            mode=settings.runtime_mode(),
            company_cnpj=settings.company_cnpj or None,
            sefaz_env=settings.sefaz_env,
            status=status,
            message=message,
            sync_state=sync_state,
            requested_nsu=requested_nsu,
            endpoint=self.sefaz_client.endpoint,
            filters_json=self._serialize_json(filters.model_dump()) if filters else None,
            state_before=self._serialize_json(state_before.as_log_dict()) if state_before else None,
        )
        self.db.add(sync_log)
        self.db.commit()
        self.db.refresh(sync_log)
        return sync_log

    def _set_sync_log_query_metadata(
        self,
        sync_log: SyncLog,
        *,
        sync_state: str,
        requested_nsu: str | None,
    ) -> None:
        sync_log.sync_state = sync_state
        sync_log.requested_nsu = requested_nsu
        sync_log.endpoint = self.sefaz_client.endpoint
        self.db.add(sync_log)
        self.db.commit()

    def _finalize_sync_log(
        self,
        sync_log: SyncLog,
        *,
        status: str,
        message: str,
        cstat: str | None = None,
        documents_found: int = 0,
        documents_saved: int = 0,
        documents_seen: int = 0,
        error_details: str | None = None,
        sync_state: str | None = None,
        requested_nsu: str | None = None,
        response_ult_nsu: str | None = None,
        response_max_nsu: str | None = None,
        state_after: NsuStateSnapshot | None = None,
    ) -> None:
        sync_log.status = status
        sync_log.finished_at = db_now()
        sync_log.cstat = cstat
        sync_log.message = message
        sync_log.documents_found = documents_found
        sync_log.documents_saved = documents_saved
        sync_log.documents_seen = documents_seen
        sync_log.error_details = error_details
        sync_log.sync_state = sync_state
        sync_log.requested_nsu = requested_nsu
        sync_log.response_ult_nsu = response_ult_nsu
        sync_log.response_max_nsu = response_max_nsu
        sync_log.state_after = self._serialize_json(state_after.as_log_dict()) if state_after else None
        self.db.add(sync_log)
        self.db.commit()

    async def _query_distribution(self, last_nsu: str) -> dict[str, Any]:
        """Request the raw distribution payload and parse it."""
        response_xml = await self.sefaz_client.query_distribution(last_nsu)
        if not response_xml:
            raise RuntimeError("Falha ao obter resposta da distribuicao")
        return DistributionParser.parse_response(response_xml)

    async def _query_access_key(self, access_key: str) -> dict[str, Any]:
        """Request the raw consChNFe payload and parse it without involving NSU."""
        return await self.sefaz_client.consultar_por_chave(access_key)

    def _persist_documents(
        self,
        documents: list[ParsedDocument],
        filters: SyncRequest,
    ) -> tuple[int, int, int, list[str]]:
        """Persist XMLs, events and optional PDFs into SQLite and storage."""
        saved_count = 0
        skipped_count = 0
        error_count = 0
        saved_paths: list[str] = []

        for document in documents:
            logger.info(
                "Documento processado: nsu=%s schema=%s family=%s status=%s bucket=%s",
                document.nsu,
                document.schema,
                document.document_family,
                document.status,
                document.storage_bucket,
            )

            saved_any = False

            try:
                issue_date = self._normalize_issue_date(document.issue_date)

                if filters.download_xml and not self._document_exists(document, file_format="XML"):
                    if document.storage_bucket == "EVENTOS":
                        xml_path = storage_manager.save_event_xml(
                            content=document.xml_content,
                            nsu=document.nsu,
                            access_key=document.access_key,
                            document_family=document.document_family,
                            reference_date=issue_date,
                        )
                    else:
                        xml_path = storage_manager.save_xml(
                            content=document.xml_content,
                            nsu=document.nsu,
                            access_key=document.access_key,
                            document_family=document.document_family,
                            status=document.status,
                            reference_date=issue_date,
                        )

                    logger.info("Documento salvo em disco: %s", xml_path)
                    self.db.add(self._build_db_document(document, xml_path, "XML", issue_date))
                    saved_count += 1
                    saved_paths.append(str(xml_path))
                    saved_any = True
                elif filters.download_xml:
                    logger.info("Documento XML ja existia: nsu=%s family=%s", document.nsu, document.document_family)

                if self._should_generate_pdf(document, filters) and not self._document_exists(document, file_format="PDF"):
                    pdf_content = self._build_mock_pdf_content(document)
                    if (
                        pdf_content is not None
                        and isinstance(pdf_content, bytes)
                        and pdf_content.startswith(b"%PDF")
                    ):
                        pdf_path = storage_manager.save_pdf(
                            content=pdf_content,
                            nsu=document.nsu,
                            access_key=document.access_key,
                            document_family=document.document_family,
                            status=document.status,
                            reference_date=issue_date,
                        )
                        logger.info("Arquivo PDF salvo em disco: %s", pdf_path)
                        self.db.add(self._build_db_document(document, pdf_path, "PDF", issue_date))
                        saved_count += 1
                        saved_paths.append(str(pdf_path))
                        saved_any = True
                    else:
                        logger.warning(
                            "Skipping PDF save for NSU=%s: invalid or missing content",
                            document.nsu,
                        )

                if not saved_any:
                    skipped_count += 1

            except Exception as exc:
                error_count += 1
                logger.error("Erro ao processar documento nsu=%s: %s", document.nsu, exc, exc_info=True)

        self.db.commit()
        return saved_count, skipped_count, error_count, saved_paths

    def _build_db_document(
        self,
        document: ParsedDocument,
        file_path,
        file_format: str,
        issue_date: datetime | None,
    ) -> Document:
        return Document(
            nsu=document.nsu,
            access_key=document.access_key,
            schema_name=document.schema,
            document_type=document.document_type,
            document_family=document.document_family,
            file_format=file_format,
            issuer_cnpj=document.issuer_cnpj,
            issuer_name=document.issuer_name,
            recipient_cnpj=document.recipient_cnpj,
            recipient_name=document.recipient_name,
            issue_date=issue_date,
            file_path=str(file_path),
            file_name=file_path.name,
            status=document.status,
            raw_xml_type=document.raw_xml_type if file_format == "XML" else "mock_pdf",
        )

    def _get_or_create_app_state(self) -> AppState:
        target_cnpj = settings.company_cnpj or None
        app_state_query = self.db.query(AppState).filter(AppState.sefaz_env == settings.sefaz_env)
        if target_cnpj:
            app_state_query = app_state_query.filter(AppState.company_cnpj == target_cnpj)
        else:
            app_state_query = app_state_query.filter(AppState.company_cnpj.is_(None))

        app_state = app_state_query.order_by(AppState.id.asc()).first()
        if not app_state and settings.sefaz_env == "homologacao":
            legacy_query = self.db.query(AppState).filter(
                or_(AppState.sefaz_env == settings.sefaz_env, AppState.sefaz_env.is_(None))
            )
            if target_cnpj:
                legacy_query = legacy_query.filter(
                    or_(AppState.company_cnpj == target_cnpj, AppState.company_cnpj.is_(None))
                )
            else:
                legacy_query = legacy_query.filter(AppState.company_cnpj.is_(None))
            app_state = legacy_query.order_by(AppState.id.asc()).first()

        if app_state:
            changed = False
            normalized_consumed = self._normalize_nsu(
                app_state.last_nsu_consumed or app_state.last_nsu,
                fallback=app_state.last_nsu or "0",
            )
            normalized_max = self._normalize_nsu(
                app_state.last_max_nsu_seen or app_state.last_max_nsu,
                fallback=app_state.last_max_nsu or normalized_consumed,
            )
            if app_state.last_nsu_consumed != normalized_consumed:
                app_state.last_nsu_consumed = normalized_consumed
                changed = True
            if app_state.last_max_nsu_seen != normalized_max:
                app_state.last_max_nsu_seen = normalized_max
                changed = True
            if app_state.last_nsu != normalized_consumed:
                app_state.last_nsu = normalized_consumed
                changed = True
            if app_state.last_max_nsu != normalized_max:
                app_state.last_max_nsu = normalized_max
                changed = True
            if not app_state.mode:
                app_state.mode = settings.runtime_mode()
                changed = True
            if not app_state.sefaz_env:
                app_state.sefaz_env = settings.sefaz_env
                changed = True
            if target_cnpj and app_state.company_cnpj != target_cnpj:
                if not app_state.company_cnpj and settings.sefaz_env == "homologacao":
                    app_state.company_cnpj = target_cnpj
                    changed = True
            if app_state.nsu_no_docs_blocked_until is None and app_state.local_blocked_until is not None:
                app_state.nsu_no_docs_blocked_until = app_state.local_blocked_until
                changed = True
            if (
                app_state.sefaz_consumo_indevido_blocked_until is None
                and app_state.sefaz_blocked_until is not None
            ):
                app_state.sefaz_consumo_indevido_blocked_until = app_state.sefaz_blocked_until
                changed = True
            if not app_state.state_updated_at:
                app_state.state_updated_at = app_state.updated_at or app_state.created_at or db_now()
                changed = True
            if changed:
                self.db.add(app_state)
                self.db.commit()
                self.db.refresh(app_state)
            return app_state

        now = db_now()
        app_state = AppState(
            company_cnpj=settings.company_cnpj or None,
            mode=settings.runtime_mode(),
            sefaz_env=settings.sefaz_env,
            last_nsu="000000000000000",
            last_max_nsu="000000000000000",
            last_nsu_consumed="000000000000000",
            last_max_nsu_seen="000000000000000",
            last_message="Modo mock pronto para sincronizar." if settings.use_mock_sefaz else "Estado NSU inicializado.",
            state_updated_at=now,
        )
        self.db.add(app_state)
        self.db.commit()
        self.db.refresh(app_state)
        return app_state

    def _snapshot_from_model(self, app_state: AppState) -> NsuStateSnapshot:
        return NsuStateSnapshot(
            id=app_state.id,
            company_cnpj=app_state.company_cnpj,
            mode=app_state.mode or settings.runtime_mode(),
            sefaz_env=app_state.sefaz_env or settings.sefaz_env,
            last_nsu_consumed=self._normalize_nsu(app_state.last_nsu_consumed or app_state.last_nsu),
            last_max_nsu_seen=self._normalize_nsu(app_state.last_max_nsu_seen or app_state.last_max_nsu),
            last_sync_at=app_state.last_sync_at,
            last_cstat=app_state.last_cstat,
            last_message=app_state.last_message,
            sefaz_blocked_until=app_state.sefaz_consumo_indevido_blocked_until or app_state.sefaz_blocked_until,
            local_blocked_until=app_state.local_blocked_until,
            nsu_no_docs_blocked_until=app_state.nsu_no_docs_blocked_until,
            sefaz_consumo_indevido_blocked_until=(
                app_state.sefaz_consumo_indevido_blocked_until or app_state.sefaz_blocked_until
            ),
            state_updated_at=app_state.state_updated_at,
            last_error_code=app_state.last_error_code,
            last_error_message=app_state.last_error_message,
            last_sync_state=app_state.last_sync_state,
            nsu_inconsistent=bool(app_state.nsu_inconsistent),
        )

    def _persist_app_state(
        self,
        *,
        last_nsu_consumed: str | None = None,
        last_max_nsu_seen: str | None = None,
        last_sync_at: datetime | None = None,
        last_cstat: str | None = None,
        last_message: str | None = None,
        local_blocked_until: datetime | None = None,
        nsu_no_docs_blocked_until: datetime | None = None,
        sefaz_consumo_indevido_blocked_until: datetime | None = None,
        last_error_code: str | None = None,
        last_error_message: str | None = None,
        last_sync_state: str | None = None,
        nsu_inconsistent: bool | None = None,
    ) -> NsuStateSnapshot:
        """Create or update the incremental sync cursor."""
        app_state = self._get_or_create_app_state()
        timestamp = db_now()

        if last_nsu_consumed is not None:
            app_state.last_nsu_consumed = self._normalize_nsu(last_nsu_consumed)
            app_state.last_nsu = app_state.last_nsu_consumed
        if last_max_nsu_seen is not None:
            app_state.last_max_nsu_seen = self._normalize_nsu(last_max_nsu_seen)
            app_state.last_max_nsu = app_state.last_max_nsu_seen

        app_state.company_cnpj = settings.company_cnpj or app_state.company_cnpj
        app_state.mode = settings.runtime_mode()
        app_state.sefaz_env = settings.sefaz_env
        app_state.last_sync_at = last_sync_at if last_sync_at is not None else app_state.last_sync_at
        app_state.last_cstat = last_cstat
        app_state.last_message = last_message
        app_state.local_blocked_until = local_blocked_until
        app_state.nsu_no_docs_blocked_until = nsu_no_docs_blocked_until
        app_state.sefaz_consumo_indevido_blocked_until = sefaz_consumo_indevido_blocked_until
        app_state.sefaz_blocked_until = sefaz_consumo_indevido_blocked_until
        app_state.last_error_code = last_error_code
        app_state.last_error_message = last_error_message
        app_state.last_sync_state = last_sync_state
        app_state.nsu_inconsistent = bool(nsu_inconsistent) if nsu_inconsistent is not None else app_state.nsu_inconsistent
        app_state.state_updated_at = timestamp

        self.db.add(app_state)
        self.db.commit()
        self.db.refresh(app_state)
        return self._snapshot_from_model(app_state)

    def _evaluate_real_query_readiness(self, snapshot: NsuStateSnapshot) -> dict[str, Any]:
        """Decide whether it makes sense to query the real SEFAZ right now."""
        now = db_now()
        consumed_int = self._parse_nsu_int(snapshot.last_nsu_consumed)
        max_int = self._parse_nsu_int(snapshot.last_max_nsu_seen)

        if snapshot.nsu_inconsistent:
            return {
                "allowed": False,
                "message": "O estado interno do NSU ficou inconsistente com a SEFAZ. A sincronizacao real foi interrompida por seguranca.",
                "error_details": snapshot.last_error_code or "INCONSISTENT_NSU_STATE",
                "blocked_until": None,
                "sync_state": RealSyncState.QUERY_BLOCKED_LOCAL.value,
                "state_after": snapshot,
            }

        if max_int > 0 and consumed_int > max_int:
            message = (
                "O cursor NSU salvo esta acima do maximo conhecido pela SEFAZ. "
                "A sincronizacao real foi interrompida por seguranca."
            )
            state_after = self._persist_app_state(
                last_nsu_consumed=snapshot.last_nsu_consumed,
                last_max_nsu_seen=snapshot.last_max_nsu_seen,
                last_message=message,
                last_error_code="LOCAL_NSU_AHEAD_OF_MAX",
                last_error_message=message,
                last_sync_state=RealSyncState.RESPONSE_589_INVALID_NSU.value,
                nsu_inconsistent=True,
                nsu_no_docs_blocked_until=snapshot.nsu_no_docs_blocked_until,
                sefaz_consumo_indevido_blocked_until=snapshot.sefaz_consumo_indevido_blocked_until,
                local_blocked_until=None,
            )
            return {
                "allowed": False,
                "message": message,
                "error_details": "LOCAL_NSU_AHEAD_OF_MAX",
                "blocked_until": None,
                "sync_state": RealSyncState.QUERY_BLOCKED_LOCAL.value,
                "state_after": state_after,
            }

        no_docs_message, no_docs_blocked_until = self._response_137_block(snapshot)
        if no_docs_message and no_docs_blocked_until and no_docs_blocked_until > now:
            return {
                "allowed": False,
                "message": no_docs_message,
                "error_details": "NSU_NO_DOCS_COOLDOWN",
                "blocked_until": no_docs_blocked_until,
                "sync_state": RealSyncState.RESPONSE_137_NO_DOCS.value,
                "state_after": snapshot,
            }

        local_block_message, local_blocked_until = self._local_nsu_block(snapshot)
        if local_block_message and local_blocked_until and local_blocked_until > now:
            if snapshot.local_blocked_until != local_blocked_until:
                snapshot = self._persist_app_state(
                    last_nsu_consumed=snapshot.last_nsu_consumed,
                    last_max_nsu_seen=snapshot.last_max_nsu_seen,
                    last_cstat=snapshot.last_cstat,
                    last_message=local_block_message,
                    local_blocked_until=local_blocked_until,
                    last_error_code="LOCAL_NSU_COOLDOWN",
                    last_error_message=local_block_message,
                    last_sync_state=RealSyncState.QUERY_BLOCKED_LOCAL.value,
                    nsu_inconsistent=False,
                    nsu_no_docs_blocked_until=snapshot.nsu_no_docs_blocked_until,
                    sefaz_consumo_indevido_blocked_until=snapshot.sefaz_consumo_indevido_blocked_until,
                )
            return {
                "allowed": False,
                "message": local_block_message,
                "error_details": "LOCAL_NSU_COOLDOWN",
                "blocked_until": local_blocked_until,
                "sync_state": RealSyncState.QUERY_BLOCKED_LOCAL.value,
                "state_after": snapshot,
            }

        logger.info(
            "Consulta real liberada. ultimo_consumido=%s max_observado=%s ultimo_cstat=%s",
            snapshot.last_nsu_consumed,
            snapshot.last_max_nsu_seen,
            snapshot.last_cstat,
        )
        return {
            "allowed": True,
            "message": None,
            "error_details": None,
            "blocked_until": None,
            "sync_state": RealSyncState.READY_TO_QUERY.value,
            "state_after": snapshot,
        }

    def _validate_response_nsu(
        self,
        *,
        request_nsu: str,
        response_ult_nsu: str,
        response_max_nsu: str,
        cstat: str,
    ) -> dict[str, Any] | None:
        request_int = self._parse_nsu_int(request_nsu)
        response_ult_int = self._parse_nsu_int(response_ult_nsu)
        response_max_int = self._parse_nsu_int(response_max_nsu)

        if response_max_int < response_ult_int:
            return {
                "message": "A SEFAZ retornou ultNSU maior que maxNSU. O estado local nao sera avancado.",
                "user_message": "A resposta da SEFAZ foi recusada por inconsistencia de NSU.",
                "error_details": "INVALID_RESPONSE_NSU_RANGE",
                "sync_state": RealSyncState.PARSE_ERROR.value,
                "mark_inconsistent": True,
            }

        if cstat != "589" and response_ult_int < request_int:
            return {
                "message": "A SEFAZ retornou ultNSU menor que o NSU enviado. O estado local nao sera avancado.",
                "user_message": "A resposta da SEFAZ foi recusada por inconsistencia de NSU.",
                "error_details": "RESPONSE_ULT_NSU_REGRESSED",
                "sync_state": RealSyncState.PARSE_ERROR.value,
                "mark_inconsistent": True,
            }

        if cstat == "589":
            return None

        if request_int > response_max_int and response_max_int > 0:
            return {
                "message": "O NSU enviado ficou acima do maxNSU retornado pela SEFAZ.",
                "user_message": "O estado interno do NSU ficou inconsistente com a SEFAZ. A sincronizacao real foi interrompida por seguranca.",
                "error_details": "REQUEST_NSU_ABOVE_RESPONSE_MAX",
                "sync_state": RealSyncState.RESPONSE_589_INVALID_NSU.value,
                "mark_inconsistent": True,
            }

        return None

    def _document_exists(self, document: ParsedDocument, file_format: str) -> bool:
        """Check whether the same family/format item is already indexed."""
        query = self.db.query(Document).filter(
            Document.nsu == document.nsu,
            Document.document_family == document.document_family,
            Document.file_format == file_format,
        )
        if document.access_key:
            query = query.filter(Document.access_key == document.access_key)
        return query.first() is not None

    def _real_sefaz_656_block(self, snapshot: NsuStateSnapshot | None = None) -> tuple[str | None, datetime | None]:
        """Return the temporary lock created after a real cStat 656."""
        snapshot = snapshot or self.get_nsu_state_snapshot()
        if (
            snapshot.sefaz_consumo_indevido_blocked_until
            and snapshot.sefaz_consumo_indevido_blocked_until > db_now()
        ):
            message = (
                "A SEFAZ bloqueou novas consultas ao NFeDistribuicaoDFe por 1 hora por consumo indevido. "
                "Isso pode acontecer ate na segunda tentativa depois de um retorno 137. "
                f"Tente novamente apos {self._format_local_clock(snapshot.sefaz_consumo_indevido_blocked_until)}."
            )
            return message, snapshot.sefaz_consumo_indevido_blocked_until

        one_hour_ago = db_now() - timedelta(hours=1)
        recent_656 = (
            self.db.query(SyncLog)
            .filter(
                SyncLog.mode == "REAL",
                or_(SyncLog.sefaz_env == settings.sefaz_env, SyncLog.sefaz_env.is_(None)),
                SyncLog.cstat == "656",
                SyncLog.started_at >= one_hour_ago,
            )
            .order_by(SyncLog.started_at.desc())
            .first()
        )
        if settings.company_cnpj:
            recent_656 = (
                self.db.query(SyncLog)
                .filter(
                    SyncLog.mode == "REAL",
                    or_(SyncLog.sefaz_env == settings.sefaz_env, SyncLog.sefaz_env.is_(None)),
                    SyncLog.company_cnpj == settings.company_cnpj,
                    SyncLog.cstat == "656",
                    SyncLog.started_at >= one_hour_ago,
                )
                .order_by(SyncLog.started_at.desc())
                .first()
            )
        if not recent_656:
            return None, None

        retry_at = recent_656.started_at + timedelta(hours=1)
        if retry_at <= db_now():
            return None, None

        message = (
            "A SEFAZ bloqueou novas consultas ao NFeDistribuicaoDFe por 1 hora por consumo indevido. "
            "Isso pode acontecer ate na segunda tentativa depois de um retorno 137. "
            f"Tente novamente apos {self._format_local_clock(retry_at)}."
        )
        return message, retry_at

    def _real_sefaz_137_block(self, snapshot: NsuStateSnapshot | None = None) -> tuple[str | None, datetime | None]:
        """Return the mandatory 1-hour wait after any real cStat 137 on this endpoint."""
        snapshot = snapshot or self.get_nsu_state_snapshot()
        blocked_until = snapshot.nsu_no_docs_blocked_until
        if blocked_until and blocked_until > db_now():
            message = (
                "A primeira consulta nao encontrou documentos. "
                "Por regra da SEFAZ, e preciso aguardar 1 hora antes de tentar novamente. "
                "Isso vale mesmo que tenha sido so a segunda tentativa. "
                f"Nova tentativa liberada apos {self._format_local_clock(blocked_until)}."
            )
            return message, blocked_until

        one_hour_ago = db_now() - timedelta(hours=1)
        recent_137_query = self.db.query(SyncLog).filter(
            SyncLog.mode == "REAL",
            or_(SyncLog.sefaz_env == settings.sefaz_env, SyncLog.sefaz_env.is_(None)),
            SyncLog.cstat == "137",
            SyncLog.started_at >= one_hour_ago,
        )
        if settings.company_cnpj:
            recent_137_query = recent_137_query.filter(SyncLog.company_cnpj == settings.company_cnpj)
        recent_137 = recent_137_query.order_by(SyncLog.started_at.desc()).first()
        if not recent_137:
            return None, None

        retry_at = recent_137.started_at + timedelta(hours=1)
        if retry_at <= db_now():
            return None, None

        message = (
            "A primeira consulta nao encontrou documentos. "
            "Por regra da SEFAZ, e preciso aguardar 1 hora antes de tentar novamente. "
            "Isso vale mesmo que tenha sido so a segunda tentativa. "
            f"Nova tentativa liberada apos {self._format_local_clock(retry_at)}."
        )
        return message, retry_at

    def _response_137_block(self, snapshot: NsuStateSnapshot) -> tuple[str | None, datetime | None]:
        """Return the mandatory 1-hour wait after cStat 137."""
        blocked_until = snapshot.nsu_no_docs_blocked_until
        if not blocked_until or blocked_until <= db_now():
            return None, None

        message = (
            "A primeira consulta nao encontrou documentos. "
            "Por regra da SEFAZ, e preciso aguardar 1 hora antes de tentar novamente. "
            "Isso vale mesmo que tenha sido so a segunda tentativa. "
            f"Nova tentativa liberada apos {self._format_local_clock(blocked_until)}."
        )
        return message, blocked_until

    def _local_nsu_block(self, snapshot: NsuStateSnapshot) -> tuple[str | None, datetime | None]:
        """Block immediate retries when the saved state shows there is nothing new to consume."""
        blocked_until = snapshot.local_blocked_until
        if not blocked_until:
            blocked_until = self._derive_local_block_until(snapshot)

        if not blocked_until or blocked_until <= db_now():
            return None, None

        message = (
            "Aguarde antes de nova consulta para evitar bloqueio da SEFAZ. "
            f"Disponivel apos {self._format_local_clock(blocked_until)}."
        )
        return message, blocked_until

    @staticmethod
    def _normalize_issue_date(value: Any) -> datetime | None:
        """Normalize date strings into naive datetimes."""
        if value is None:
            return None

        if isinstance(value, datetime):
            return value.replace(tzinfo=None)

        if isinstance(value, str):
            candidate = value.strip()
            if not candidate:
                return None

            try:
                return datetime.fromisoformat(candidate.replace("Z", "+00:00")).replace(tzinfo=None)
            except ValueError:
                for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
                    try:
                        return datetime.strptime(candidate, fmt)
                    except ValueError:
                        continue

        return None

    @staticmethod
    def _normalize_filters(filters: SyncRequest) -> SyncRequest:
        """Return a normalized copy of the user filter payload."""
        data = filters.model_dump()
        data["document_family"] = normalize_document_family(data.get("document_family"))
        data["status"] = normalize_simple_status(data.get("status"))
        return SyncRequest.model_validate(data)

    def _validate_filter_request(
        self,
        filters: SyncRequest,
        preflight_estimate: int,
        real_snapshot: dict[str, Any],
    ) -> SyncResponse | None:
        """Validate the simplified pre-download filter payload."""
        if not filters.download_xml and not filters.download_pdf:
            return self._build_sync_response(
                success=False,
                message="Selecione pelo menos XML ou PDF antes de iniciar o download",
                documents_found=0,
                documents_saved=0,
                error_details="DOWNLOAD_FORMAT_REQUIRED",
                estimated_files=preflight_estimate,
                recent_real_requests=real_snapshot["recent_real_requests"],
                safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                next_safe_at=real_snapshot["next_safe_at"],
                alert_level="error",
                warnings=[],
            )

        if not filters.access_key and filters.date_from and filters.date_to and filters.date_from > filters.date_to:
            return self._build_sync_response(
                success=False,
                message="A data inicial nao pode ser maior que a data final",
                documents_found=0,
                documents_saved=0,
                error_details="INVALID_DATE_RANGE",
                estimated_files=preflight_estimate,
                recent_real_requests=real_snapshot["recent_real_requests"],
                safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                next_safe_at=real_snapshot["next_safe_at"],
                alert_level="error",
                warnings=[],
            )

        if not settings.use_mock_sefaz and filters.access_key and not self._is_exact_access_key(filters.access_key):
            return self._build_sync_response(
                success=False,
                message="Para o teste real por chave, informe a chave completa com 44 digitos numericos.",
                documents_found=0,
                documents_saved=0,
                error_details="INVALID_REAL_ACCESS_KEY",
                estimated_files=preflight_estimate,
                recent_real_requests=real_snapshot["recent_real_requests"],
                safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                next_safe_at=real_snapshot["next_safe_at"],
                alert_level="error",
                warnings=[],
            )

        period_days = self._period_days(filters.date_from, filters.date_to)
        if (
            not settings.use_mock_sefaz
            and not filters.access_key
            and period_days is not None
            and period_days > settings.real_max_period_days
        ):
            return self._build_sync_response(
                success=False,
                message="Para testes reais, use periodos menores.",
                documents_found=0,
                documents_saved=0,
                error_details="REAL_PERIOD_TOO_LARGE",
                estimated_files=preflight_estimate,
                recent_real_requests=real_snapshot["recent_real_requests"],
                safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                next_safe_at=real_snapshot["next_safe_at"],
                alert_level="error",
                warnings=[],
            )

        if not settings.use_mock_sefaz and preflight_estimate > settings.max_files_per_operation:
            return self._build_sync_response(
                success=False,
                message=(
                    f"Essa operacao excede o limite de {settings.max_files_per_operation} arquivos. "
                    "Refine os filtros."
                ),
                documents_found=0,
                documents_saved=0,
                error_details="PREVIEW_MAX_FILES_PER_OPERATION",
                estimated_files=preflight_estimate,
                recent_real_requests=real_snapshot["recent_real_requests"],
                safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                next_safe_at=real_snapshot["next_safe_at"],
                alert_level="error",
                warnings=[],
            )

        if not settings.use_mock_sefaz and filters.download_pdf and not filters.download_xml:
            return self._build_sync_response(
                success=False,
                message="Para gerar PDF no modo real, selecione XML tambem. O PDF sera gerado localmente a partir do XML salvo.",
                documents_found=0,
                documents_saved=0,
                error_details="REAL_PDF_REQUIRES_XML",
                estimated_files=preflight_estimate,
                recent_real_requests=real_snapshot["recent_real_requests"],
                safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                next_safe_at=real_snapshot["next_safe_at"],
                alert_level="error",
                warnings=[],
            )

        return None

    def _validate_real_family_support(
        self,
        filters: SyncRequest,
        real_snapshot: dict[str, Any],
        preflight_estimate: int,
    ) -> SyncResponse | None:
        """Keep the UI future-proof without pretending unsupported backends exist."""
        if settings.use_mock_sefaz:
            return None

        if filters.document_family not in {"TODOS", *REAL_IMPLEMENTED_DOCUMENT_FAMILIES}:
            return self._build_sync_response(
                success=False,
                message=f"Tipo documental {filters.document_family} ainda nao implementado no modo real",
                documents_found=0,
                documents_saved=0,
                error_details="REAL_FAMILY_NOT_IMPLEMENTED",
                estimated_files=preflight_estimate,
                recent_real_requests=real_snapshot["recent_real_requests"],
                safe_requests_remaining=real_snapshot["safe_requests_remaining"],
                next_safe_at=real_snapshot["next_safe_at"],
                alert_level="error",
                warnings=[],
            )

        return None

    @staticmethod
    def _build_mode_notes(filters: SyncRequest) -> list[str]:
        notes: list[str] = []
        if not settings.use_mock_sefaz and filters.access_key:
            notes.append("consulta direta por chave via consChNFe; este modo nao envia NSU nem altera o cursor incremental")
        elif not settings.use_mock_sefaz:
            notes.append("consulta incremental por NSU via distNSU")
        if not settings.use_mock_sefaz and filters.document_family == "TODOS":
            notes.append("modo real atual sincroniza apenas NF-e")
        if not settings.use_mock_sefaz and filters.download_pdf:
            notes.append("no modo real, o XML vem da SEFAZ e o PDF e gerado localmente a partir do XML salvo")
        return notes

    def _apply_sync_filters(self, documents: list[ParsedDocument], filters: SyncRequest) -> list[ParsedDocument]:
        """Apply the simple pre-download filters after parsing."""
        filtered: list[ParsedDocument] = []

        for document in documents:
            issue_date = self._normalize_issue_date(document.issue_date)

            if filters.document_family != "TODOS" and document.document_family != filters.document_family:
                continue

            if filters.status != "todas" and document.status != filters.status:
                continue

            if filters.date_from and issue_date and issue_date.date() < filters.date_from:
                continue

            if filters.date_to and issue_date and issue_date.date() > filters.date_to:
                continue

            if filters.access_key and filters.access_key not in (document.access_key or ""):
                continue

            if filters.issuer and not self._contains_any(filters.issuer, document.issuer_name, document.issuer_cnpj):
                continue

            if filters.recipient and not self._contains_any(filters.recipient, document.recipient_name, document.recipient_cnpj):
                continue

            if filters.search_text and not self._contains_any(
                filters.search_text,
                document.access_key,
                document.document_type,
                document.document_family,
                document.issuer_name,
                document.issuer_cnpj,
                document.recipient_name,
                document.recipient_cnpj,
                document.status,
            ):
                continue

            filtered.append(document)

        return filtered

    @staticmethod
    def _contains_any(needle: str, *values: Any) -> bool:
        search = needle.strip().lower()
        if not search:
            return True
        for value in values:
            if value and search in str(value).lower():
                return True
        return False

    def _build_final_message(
        self,
        *,
        cstat: str,
        source_count: int,
        filtered_count: int,
        saved_count: int,
        skipped_count: int,
        no_docs_blocked_until: datetime | None,
        notes: list[str],
    ) -> str:
        if cstat == "137":
            message = (
                "A primeira consulta nao encontrou documentos. "
                "Por regra da SEFAZ, e preciso aguardar 1 hora antes de tentar novamente. "
                "Isso vale mesmo que tenha sido so a segunda tentativa. "
                f"Nova tentativa liberada apos {self._format_local_clock(no_docs_blocked_until)}."
            )
        elif filtered_count == 0:
            message = "Nenhum documento compativel com os filtros informados"
        elif settings.use_mock_sefaz:
            message = "Sincronizacao mock concluida com sucesso"
        else:
            message = f"Download concluido com seguranca. {saved_count} item(ns) salvo(s)"

        if skipped_count:
            message = f"{message} ({skipped_count} item(ns) ja existentes)"
        if source_count and filtered_count != source_count:
            message = f"{message}. {filtered_count} de {source_count} documento(s) passaram pelos filtros"
        if notes:
            message = f"{message}. {'; '.join(notes)}"

        return message

    @staticmethod
    def _build_access_key_final_message(
        *,
        cstat: str,
        filtered_count: int,
        saved_count: int,
        skipped_count: int,
        access_key: str,
        notes: list[str],
        saved_paths: list[str],
    ) -> str:
        if cstat == "137" or filtered_count == 0:
            message = (
                "A primeira consulta nao encontrou documentos. "
                "Por regra da SEFAZ, e preciso aguardar 1 hora antes de tentar novamente. "
                "Isso vale mesmo que tenha sido so a segunda tentativa. "
                "Nenhum documento encontrado para essa chave de acesso. "
                "Verifique se a chave esta correta e se o CNPJ do certificado e destinatario ou emitente desta NF."
            )
        elif saved_count == 1 and len(saved_paths) == 1:
            message = f"Arquivo salvo em: {saved_paths[0]}"
        elif saved_count > 0:
            message = f"Consulta por chave concluida com seguranca. {saved_count} item(ns) salvo(s)"
        else:
            message = f"Nenhum novo arquivo precisou ser salvo para a chave {access_key}; os documentos ja estavam indexados."

        if skipped_count and saved_count > 0:
            message = f"{message} ({skipped_count} item(ns) ja existentes)"
        if notes:
            message = f"{message}. {'; '.join(notes)}"

        return message

    @staticmethod
    def _should_generate_pdf(document: ParsedDocument, filters: SyncRequest) -> bool:
        """Generate a simple companion PDF when the flow can do so honestly."""
        return (
            filters.download_pdf
            and (settings.use_mock_sefaz or document.document_family == "NFE")
            and document.storage_bucket != "EVENTOS"
            and document.status != "resumo"
        )

    @staticmethod
    def _build_mock_pdf_content(document: ParsedDocument) -> bytes:
        """Generate a small but valid PDF file for mock and local XML companions."""
        lines = [
            "%PDF-1.4",
            "1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj",
            "2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj",
            "3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << >> >> endobj",
        ]
        text = (
            f"{document.document_type or document.document_family} "
            f"{document.access_key or document.nsu} "
            f"{document.status}"
        )
        footer = "PDF local gerado a partir do XML salvo" if not settings.use_mock_sefaz else "PDF mock local"
        stream = f"BT /F1 18 Tf 48 780 Td ({text}) Tj 0 -28 Td ({footer}) Tj ET"
        lines.append(f"4 0 obj << /Length {len(stream)} >> stream {stream} endstream endobj")
        lines.append("xref 0 5")
        lines.append("0000000000 65535 f ")
        lines.append("0000000010 00000 n ")
        lines.append("0000000060 00000 n ")
        lines.append("0000000117 00000 n ")
        lines.append("0000000210 00000 n ")
        lines.append("trailer << /Size 5 /Root 1 0 R >>")
        lines.append("startxref")
        lines.append("320")
        lines.append("%%EOF")
        return "\n".join(lines).encode("latin-1", errors="replace")

    @staticmethod
    def _period_days(start: date | None, end: date | None) -> int | None:
        if not start or not end:
            return None
        return (end - start).days + 1

    def _estimate_requested_files(self, filters: SyncRequest) -> int:
        """Create a conservative preflight estimate for the UI and real-mode safety."""
        format_count = int(filters.download_xml) + int(filters.download_pdf)
        if format_count == 0:
            return 0

        if filters.access_key:
            return format_count

        period_days = self._period_days(filters.date_from, filters.date_to)
        if period_days is None:
            period_days = 7 if settings.use_mock_sefaz else 14

        family_rate = {
            "TODOS": 3,
            "NFE": 2,
            "NFSE": 1,
            "CTE": 1,
            "MDFE": 1,
        }.get(filters.document_family, 2)

        estimated_documents = max(1, period_days * family_rate)
        if filters.issuer or filters.recipient:
            estimated_documents = max(1, ceil(estimated_documents / 2))
        if filters.search_text:
            estimated_documents = max(1, ceil(estimated_documents / 2))

        return estimated_documents * format_count

    @staticmethod
    def _is_exact_access_key(value: str | None) -> bool:
        candidate = (value or "").strip()
        return len(candidate) == 44 and candidate.isdigit()

    def _estimate_files_from_documents(self, documents: list[ParsedDocument], filters: SyncRequest) -> int:
        """Estimate the final number of files before persisting them."""
        total = 0
        for document in documents:
            if filters.download_xml:
                total += 1
            if self._should_generate_pdf(document, filters):
                total += 1
        return total

    def _next_no_docs_retry_at(self, cstat: str) -> datetime | None:
        if settings.use_mock_sefaz or cstat != "137":
            return None
        return db_now() + timedelta(hours=1)

    def _next_local_retry_at(self, consumed_nsu: str, max_nsu: str, cstat: str) -> datetime | None:
        if settings.use_mock_sefaz:
            return None
        if cstat != "138":
            return None
        if self._parse_nsu_int(consumed_nsu) < self._parse_nsu_int(max_nsu):
            return None
        if self._parse_nsu_int(max_nsu) == 0:
            return None
        return db_now() + timedelta(minutes=settings.real_nsu_retry_cooldown_minutes)

    def _derive_local_block_until(self, snapshot: NsuStateSnapshot) -> datetime | None:
        if settings.use_mock_sefaz:
            return None
        if snapshot.local_blocked_until:
            return snapshot.local_blocked_until
        if not snapshot.last_sync_at or snapshot.last_cstat != "138":
            return None
        if self._parse_nsu_int(snapshot.last_nsu_consumed) < self._parse_nsu_int(snapshot.last_max_nsu_seen):
            return None
        if self._parse_nsu_int(snapshot.last_max_nsu_seen) == 0:
            return None
        candidate = snapshot.last_sync_at + timedelta(minutes=settings.real_nsu_retry_cooldown_minutes)
        return candidate if candidate > db_now() else None

    @staticmethod
    def _serialize_json(payload: dict[str, Any]) -> str:
        return json.dumps(payload, ensure_ascii=True, sort_keys=True, default=str)

    @staticmethod
    def _build_sync_response(
        *,
        success: bool,
        message: str,
        documents_found: int,
        documents_saved: int,
        cstat: str | None = None,
        next_nsu: str | None = None,
        error_details: str | None = None,
        blocked_until: datetime | None = None,
        next_safe_at: datetime | None = None,
        estimated_files: int | None = None,
        recent_real_requests: int | None = None,
        safe_requests_remaining: int | None = None,
        alert_level: str | None = None,
        documents_failed: int = 0,
        storage_path: str | None = None,
        warnings: list[str] | None = None,
        sync_state: str | None = None,
    ) -> SyncResponse:
        return SyncResponse(
            success=success,
            message=message,
            documents_found=documents_found,
            documents_saved=documents_saved,
            cstat=cstat,
            next_nsu=next_nsu,
            error_details=error_details,
            blocked_until=blocked_until,
            next_safe_at=next_safe_at,
            estimated_files=estimated_files,
            recent_real_requests=recent_real_requests,
            safe_requests_remaining=safe_requests_remaining,
            alert_level=alert_level,
            documents_failed=documents_failed,
            storage_path=storage_path,
            warnings=warnings or [],
            sync_state=sync_state,
        )

    @staticmethod
    def _normalize_nsu(value: Any, fallback: str = "0", strict: bool = False) -> str:
        candidate = str(value if value is not None else fallback).strip()
        if not candidate:
            candidate = fallback
        if not candidate.isdigit():
            if strict:
                raise ValueError("NSU deve conter apenas digitos")
            candidate = str(fallback).strip() or "0"
        normalized = f"{int(candidate):015d}"
        return normalized

    @staticmethod
    def _parse_nsu_int(value: Any) -> int:
        try:
            return int(str(value or "0").strip())
        except (TypeError, ValueError):
            return 0

    def _max_nsu(self, first: str, second: str) -> str:
        return self._normalize_nsu(
            first if self._parse_nsu_int(first) >= self._parse_nsu_int(second) else second
        )

    @staticmethod
    def _minutes_until(target: datetime | None) -> int | None:
        if not target:
            return None
        delta = target - db_now()
        if delta.total_seconds() <= 0:
            return 0
        return max(1, ceil(delta.total_seconds() / 60))

    @staticmethod
    def _format_local_clock(utc_naive_value: datetime) -> str:
        """Format timestamps in the application's Brazilian presentation style."""
        return format_block_until(utc_naive_value)


async def run_manual_sync(db: Session, filters: SyncRequest | None = None) -> SyncResponse:
    """Entry point used by the manual sync route."""
    service = SyncService(db)
    return await service.run_sync(filters or SyncRequest())


def reset_manual_nsu_state(db: Session, payload: NsuResetRequest) -> NsuResetResponse:
    """Entry point used by the administrative recovery route."""
    service = SyncService(db)
    return service.reset_nsu_state(payload)

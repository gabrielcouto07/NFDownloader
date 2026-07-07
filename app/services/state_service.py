"""Persistent operational state for incremental NFS-e distribution."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import json
from pathlib import Path

from app.config import settings
from app.utils import clean_cnpj, db_now, logger


@dataclass
class NsuState:
    """Represent the persisted incremental cursor for one CNPJ/type/environment."""

    company_cnpj: str
    query_type: str
    environment: str
    last_nsu: int
    next_nsu: int
    updated_at: datetime | None = None
    last_batch_docs: int = 0
    last_batch_min_date: datetime | None = None
    last_batch_max_date: datetime | None = None
    batches_processed: int = 0
    documents_read: int = 0
    docs_read_total_historico: int = 0
    documents_in_period: int = 0
    stop_reason: str | None = None
    rate_limited: bool = False

    @classmethod
    def from_payload(cls, payload: dict) -> "NsuState":
        last_nsu = max(0, int(payload.get("last_nsu", 0) or 0))
        next_nsu = payload.get("next_nsu")
        try:
            normalized_next_nsu = max(0, int(next_nsu))
        except (TypeError, ValueError):
            normalized_next_nsu = last_nsu + 1

        return cls(
            company_cnpj=clean_cnpj(str(payload.get("cnpj") or payload.get("company_cnpj") or "")),
            query_type=str(payload.get("tipo") or payload.get("query_type") or "recebidas"),
            environment=str(payload.get("ambiente") or payload.get("environment") or settings.sefaz_env),
            last_nsu=last_nsu,
            next_nsu=normalized_next_nsu,
            updated_at=_parse_datetime(payload.get("updated_at")),
            last_batch_docs=int(payload.get("last_batch_docs", payload.get("documents_read", 0)) or 0),
            last_batch_min_date=_parse_datetime(payload.get("last_batch_min_date")),
            last_batch_max_date=_parse_datetime(payload.get("last_batch_max_date")),
            batches_processed=int(payload.get("batches_processed", payload.get("last_batch_count", 0)) or 0),
            documents_read=int(payload.get("documents_read", 0) or 0),
            docs_read_total_historico=int(payload.get("docs_lidos_total_historico", payload.get("documents_read", 0)) or 0),
            documents_in_period=int(payload.get("documents_in_period", 0) or 0),
            stop_reason=str(payload.get("stop_reason")) if payload.get("stop_reason") else None,
            rate_limited=bool(payload.get("rate_limited", False)),
        )


@dataclass
class SyncProgressState:
    """Represent the visible incremental progress toward the desired period."""

    company_cnpj: str
    query_type: str
    environment: str
    desired_period_start: date | None
    desired_period_end: date | None
    last_interval_start: datetime | None
    last_interval_end: datetime | None
    next_nsu: int
    status: str
    updated_at: datetime | None = None

    @classmethod
    def from_payload(cls, payload: dict) -> "SyncProgressState":
        return cls(
            company_cnpj=clean_cnpj(str(payload.get("cnpj") or "")),
            query_type=str(payload.get("tipo") or "recebidas"),
            environment=str(payload.get("ambiente") or settings.sefaz_env),
            desired_period_start=_parse_date(payload.get("periodo_desejado_inicio")),
            desired_period_end=_parse_date(payload.get("periodo_desejado_fim")),
            last_interval_start=_parse_datetime(payload.get("ultimo_intervalo_lido_inicio")),
            last_interval_end=_parse_datetime(payload.get("ultimo_intervalo_lido_fim")),
            next_nsu=max(0, int(payload.get("next_nsu", 0) or 0)),
            status=str(payload.get("status") or "sem_progresso"),
            updated_at=_parse_datetime(payload.get("updated_at")),
        )


@dataclass
class RateLimitState:
    """Represent the current shared cooldown for the official NFS-e API."""

    blocked_until: datetime
    reason: str
    last_status: int | None = None
    endpoint: str | None = None
    retry_after_seconds: int | None = None
    created_at: datetime | None = None

    def is_active(self) -> bool:
        return self.blocked_until > db_now()

    def remaining_seconds(self) -> int:
        return max(0, int((self.blocked_until - db_now()).total_seconds()))


class StateService:
    """Store last NSU and rate-limit state in JSON files under NFSE/.state."""

    def __init__(self, state_dir: Path | None = None) -> None:
        self.state_dir = state_dir or settings.get_nfse_state_dir()
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def get_nsu_state(self, *, company_cnpj: str, query_type: str, environment: str) -> NsuState | None:
        """Return the persisted incremental cursor for the requested scope."""
        file_path = self._last_nsu_file(company_cnpj=company_cnpj, query_type=query_type, environment=environment)
        payload = self._read_json(file_path)
        if not payload:
            logger.info(
                "State inexistente. arquivo=%s cnpj=%s tipo=%s ambiente=%s",
                file_path,
                clean_cnpj(company_cnpj),
                query_type,
                environment,
            )
            return None

        try:
            state = NsuState.from_payload(payload)
        except (TypeError, ValueError):
            logger.warning("Arquivo de state NSU invalido ignorado: %s", file_path)
            return None

        logger.info(
            "State carregado. arquivo=%s cnpj=%s tipo=%s ambiente=%s last_nsu=%s next_nsu=%s",
            file_path,
            state.company_cnpj or clean_cnpj(company_cnpj),
            state.query_type,
            state.environment,
            state.last_nsu,
            state.next_nsu,
        )
        return state

    def save_last_nsu(
        self,
        *,
        company_cnpj: str,
        query_type: str,
        environment: str,
        last_nsu: int,
        next_nsu: int | None = None,
        last_batch_docs: int = 0,
        last_batch_min_date: datetime | None = None,
        last_batch_max_date: datetime | None = None,
        batches_processed: int,
        documents_read: int,
        documents_in_period: int,
        stop_reason: str,
        rate_limited: bool,
    ) -> NsuState:
        """Persist the operational cursor after a real execution."""
        file_path = self._last_nsu_file(company_cnpj=company_cnpj, query_type=query_type, environment=environment)
        state = NsuState(
            company_cnpj=clean_cnpj(company_cnpj),
            query_type=query_type,
            environment=environment,
            last_nsu=max(0, int(last_nsu)),
            next_nsu=max(0, int(next_nsu if next_nsu is not None else last_nsu + 1)),
            updated_at=db_now(),
            last_batch_docs=max(0, int(last_batch_docs)),
            last_batch_min_date=last_batch_min_date,
            last_batch_max_date=last_batch_max_date,
            batches_processed=max(0, int(batches_processed)),
            documents_read=max(0, int(documents_read)),
            docs_read_total_historico=0,
            documents_in_period=max(0, int(documents_in_period)),
            stop_reason=stop_reason,
            rate_limited=bool(rate_limited),
        )
        previous_payload = self._read_json(file_path) or {}
        previous_total = max(0, int(previous_payload.get("docs_lidos_total_historico", 0) or 0))
        previous_last_nsu = max(0, int(previous_payload.get("last_nsu", 0) or 0))
        if state.last_nsu > previous_last_nsu:
            state.docs_read_total_historico = previous_total + state.documents_read
        else:
            state.docs_read_total_historico = max(previous_total, state.documents_read)
        payload = {
            "cnpj": state.company_cnpj,
            "tipo": state.query_type,
            "ambiente": state.environment,
            "last_nsu": state.last_nsu,
            "next_nsu": state.next_nsu,
            "updated_at": state.updated_at.isoformat() if state.updated_at else None,
            "last_batch_docs": state.last_batch_docs,
            "last_batch_min_date": state.last_batch_min_date.isoformat() if state.last_batch_min_date else None,
            "last_batch_max_date": state.last_batch_max_date.isoformat() if state.last_batch_max_date else None,
            "batches_processed": state.batches_processed,
            "documents_read": state.documents_read,
            "docs_lidos_total_historico": state.docs_read_total_historico,
            "documents_in_period": state.documents_in_period,
            "stop_reason": stop_reason,
            "rate_limited": state.rate_limited,
        }
        self._write_json(file_path, payload)
        logger.info(
            "State salvo. arquivo=%s cnpj=%s tipo=%s ambiente=%s last_nsu=%s next_nsu=%s",
            file_path,
            state.company_cnpj,
            state.query_type,
            state.environment,
            state.last_nsu,
            state.next_nsu,
        )
        return state

    def get_sync_progress(self, *, company_cnpj: str, query_type: str, environment: str) -> SyncProgressState | None:
        """Return the persisted human-readable progress snapshot for the requested scope."""
        file_path = self._sync_progress_file(company_cnpj=company_cnpj, query_type=query_type, environment=environment)
        payload = self._read_json(file_path)
        if not payload:
            return None
        try:
            return SyncProgressState.from_payload(payload)
        except (TypeError, ValueError):
            logger.warning("Arquivo de progresso invalido ignorado: %s", file_path)
            return None

    def save_sync_progress(
        self,
        *,
        company_cnpj: str,
        query_type: str,
        environment: str,
        desired_period_start: date | None,
        desired_period_end: date | None,
        last_interval_start: datetime | None,
        last_interval_end: datetime | None,
        next_nsu: int,
        status: str,
    ) -> SyncProgressState:
        """Persist the visible progress of the incremental sync toward a desired period."""
        file_path = self._sync_progress_file(company_cnpj=company_cnpj, query_type=query_type, environment=environment)
        state = SyncProgressState(
            company_cnpj=clean_cnpj(company_cnpj),
            query_type=query_type,
            environment=environment,
            desired_period_start=desired_period_start,
            desired_period_end=desired_period_end,
            last_interval_start=last_interval_start,
            last_interval_end=last_interval_end,
            next_nsu=max(0, int(next_nsu)),
            status=status,
            updated_at=db_now(),
        )
        payload = {
            "cnpj": state.company_cnpj,
            "tipo": state.query_type,
            "ambiente": state.environment,
            "periodo_desejado_inicio": state.desired_period_start.isoformat() if state.desired_period_start else None,
            "periodo_desejado_fim": state.desired_period_end.isoformat() if state.desired_period_end else None,
            "ultimo_intervalo_lido_inicio": state.last_interval_start.isoformat() if state.last_interval_start else None,
            "ultimo_intervalo_lido_fim": state.last_interval_end.isoformat() if state.last_interval_end else None,
            "next_nsu": state.next_nsu,
            "status": state.status,
            "updated_at": state.updated_at.isoformat() if state.updated_at else None,
        }
        self._write_json(file_path, payload)
        logger.info(
            "Progresso salvo. arquivo=%s cnpj=%s tipo=%s ambiente=%s status=%s next_nsu=%s",
            file_path,
            state.company_cnpj,
            state.query_type,
            state.environment,
            state.status,
            state.next_nsu,
        )
        return state

    def reset_last_nsu(self, *, company_cnpj: str, query_type: str, environment: str, target_nsu: int) -> NsuState:
        """Explicitly reset the persisted NSU cursor."""
        last_nsu = max(0, int(target_nsu) - 1) if int(target_nsu) > 0 else 0
        return self.save_last_nsu(
            company_cnpj=company_cnpj,
            query_type=query_type,
            environment=environment,
            last_nsu=last_nsu,
            next_nsu=max(0, int(target_nsu)),
            last_batch_docs=0,
            last_batch_min_date=None,
            last_batch_max_date=None,
            batches_processed=0,
            documents_read=0,
            documents_in_period=0,
            stop_reason="manual_reset",
            rate_limited=False,
        )

    def get_rate_limit(self, *, company_cnpj: str, environment: str) -> RateLimitState | None:
        """Return the active shared rate-limit cooldown, if any."""
        file_path = self._rate_limit_file(company_cnpj=company_cnpj, environment=environment)
        payload = self._read_json(file_path)
        if not payload:
            return None

        try:
            state = RateLimitState(
                blocked_until=datetime.fromisoformat(str(payload["blocked_until"])),
                reason=str(
                    payload.get("reason") or payload.get("message") or "HTTP 429 - limite temporario da API oficial NFS-e"
                ),
                last_status=int(payload["last_status"]) if payload.get("last_status") is not None else None,
                endpoint=str(payload["endpoint"]) if payload.get("endpoint") else None,
                retry_after_seconds=(
                    int(payload["retry_after_seconds"]) if payload.get("retry_after_seconds") is not None else None
                ),
                created_at=_parse_datetime(payload.get("created_at") or payload.get("updated_at")),
            )
        except (KeyError, TypeError, ValueError):
            logger.warning("Arquivo de rate limit invalido ignorado: %s", file_path)
            return None

        if not state.is_active():
            self.clear_rate_limit(company_cnpj=company_cnpj, environment=environment)
            return None
        logger.info(
            "Rate limit ativo carregado. arquivo=%s cnpj=%s ambiente=%s bloqueado_ate=%s motivo=%s",
            file_path,
            clean_cnpj(company_cnpj),
            environment,
            state.blocked_until,
            state.reason,
        )
        return state

    def save_rate_limit(
        self,
        *,
        company_cnpj: str,
        environment: str,
        blocked_until: datetime,
        reason: str,
        last_status: int | None,
        endpoint: str | None,
        retry_after_seconds: int | None,
    ) -> Path:
        """Persist the shared API cooldown."""
        file_path = self._rate_limit_file(company_cnpj=company_cnpj, environment=environment)
        payload = {
            "blocked": True,
            "blocked_until": blocked_until.isoformat(),
            "reason": reason,
            "last_status": last_status,
            "endpoint": endpoint,
            "retry_after_seconds": retry_after_seconds,
            "created_at": db_now().isoformat(),
        }
        self._write_json(file_path, payload)
        logger.warning(
            "Rate limit salvo. arquivo=%s cnpj=%s ambiente=%s bloqueado_ate=%s motivo=%s",
            file_path,
            clean_cnpj(company_cnpj),
            environment,
            blocked_until,
            reason,
        )
        return file_path

    def clear_rate_limit(self, *, company_cnpj: str, environment: str) -> None:
        """Delete the shared cooldown marker if it exists."""
        file_path = self._rate_limit_file(company_cnpj=company_cnpj, environment=environment)
        try:
            file_path.unlink()
        except FileNotFoundError:
            return
        logger.info("Rate limit removido. arquivo=%s", file_path)

    def _last_nsu_file(self, *, company_cnpj: str, query_type: str, environment: str) -> Path:
        cnpj = clean_cnpj(company_cnpj) or "sem_cnpj"
        normalized_type = "recebidas" if query_type == "recebidas" else "emitidas"
        normalized_environment = "producao" if environment == "producao" else "homologacao"
        return self.state_dir / f"last_nsu_{cnpj}_{normalized_type}_{normalized_environment}.json"

    def _rate_limit_file(self, *, company_cnpj: str, environment: str) -> Path:
        cnpj = clean_cnpj(company_cnpj) or "sem_cnpj"
        normalized_environment = "producao" if environment == "producao" else "homologacao"
        return self.state_dir / f"rate_limit_{cnpj}_{normalized_environment}.json"

    def _sync_progress_file(self, *, company_cnpj: str, query_type: str, environment: str) -> Path:
        cnpj = clean_cnpj(company_cnpj) or "sem_cnpj"
        normalized_type = "recebidas" if query_type == "recebidas" else "emitidas"
        normalized_environment = "producao" if environment == "producao" else "homologacao"
        return self.state_dir / f"sync_progress_{cnpj}_{normalized_type}_{normalized_environment}.json"

    @staticmethod
    def _read_json(file_path: Path) -> dict | None:
        if not file_path.exists():
            return None
        try:
            return json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    @staticmethod
    def _write_json(file_path: Path, payload: dict) -> None:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = file_path.with_suffix(f"{file_path.suffix}.tmp")
        temp_path.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")
        temp_path.replace(file_path)


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None

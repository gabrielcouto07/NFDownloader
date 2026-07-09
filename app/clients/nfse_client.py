"""
Dedicated NFS-e client.

The real integration uses the official NFS-e national APIs with mutual TLS.
For contributors, the official ADN API is incremental by NSU, so period and
recebidas/emitidas filters are applied after parsing the distributed XML files.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
import gzip
import math
import os
from pathlib import Path
import re
import time as time_module
from typing import Any, Callable
from zoneinfo import ZoneInfo

from lxml import etree
import requests

from app.cert_handler import CertificateHandler
from app.config import settings
from app.constants import normalize_nfse_query_type
from app.utils import clean_cnpj, db_now, logger


class NfseClientError(RuntimeError):
    """Base error for NFS-e integration issues."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "API_HTTP_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        self.error_code = error_code
        self.details = details or {}
        super().__init__(message)


class NfseAuthenticationError(NfseClientError):
    """Raised when authentication or certificate access fails."""


class NfseSslError(NfseAuthenticationError):
    """Raised when the mutual TLS handshake or certificate files fail."""


class NfseConfigurationError(NfseClientError):
    """Raised when the real integration is not configured."""


class NfseRateLimitError(NfseClientError):
    """Raised when the official service asks the client to wait before retrying."""

    def __init__(
        self,
        *,
        endpoint: str,
        blocked_until: datetime,
        retry_after_seconds: int,
        retry_after_header: str | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.blocked_until = blocked_until
        self.retry_after_seconds = retry_after_seconds
        self.retry_after_header = retry_after_header
        super().__init__(
            "A API oficial da NFS-e respondeu com limite temporario de consultas (429).",
            error_code="RATE_LIMIT",
            details={
                "endpoint": endpoint,
                "retry_after_seconds": retry_after_seconds,
                "retry_after_header": retry_after_header,
            },
        )


@dataclass
class NfseRemoteDocument:
    """Normalized NFS-e document returned by the client."""

    document_id: str
    number: str
    series: str | None
    issue_date: datetime
    query_type: str
    issuer_name: str | None
    issuer_cnpj: str | None
    recipient_name: str | None
    recipient_cnpj: str | None
    access_key: str | None = None
    xml_content: str | None = None
    pdf_content: bytes | None = None
    nsu: int | None = None
    document_source: str = "MOCK"
    intermediary_cnpj: str | None = None
    intermediary_name: str | None = None
    service_value: str | None = None
    city: str | None = None
    competence: str | None = None
    classification_reason: str | None = None
    xml_file_path: str | None = None

    @property
    def status(self) -> str:
        if self.query_type == "indefinido":
            return "indefinida"
        return "recebida" if self.query_type == "recebidas" else "emitida"

    @property
    def document_type(self) -> str:
        if self.query_type == "indefinido":
            return "NFS-e indefinida"
        return "NFS-e recebida" if self.query_type == "recebidas" else "NFS-e emitida"


@dataclass
class NfseFetchResult:
    """Batch result returned by the client."""

    documents: list[NfseRemoteDocument]
    start_nsu: int = 0
    end_nsu: int = 0
    batches_processed: int = 0
    last_nsu: int = 0
    next_nsu: int = 0
    reached_end: bool = False
    warnings: list[str] = field(default_factory=list)
    integration_status: str = "mock"
    documents_read: int = 0
    docs_in_period: int = 0
    empty_filter_batches: int = 0
    stop_reason: str = "completed"
    api_documents_found: bool = False
    period_overshot: bool = False
    batch_date_min: datetime | None = None
    batch_date_max: datetime | None = None
    overall_date_min: datetime | None = None
    overall_date_max: datetime | None = None
    documents_outside_period: int = 0
    matching_documents_found: int = 0
    adn_documents_received: int = 0
    filtered_out_by_direction: int = 0
    filtered_out_by_date: int = 0
    filtered_out_by_search: int = 0
    adn_statuses: list[str] = field(default_factory=list)
    search_attempts: list[dict[str, Any]] = field(default_factory=list)
    search_warning_code: str | None = None
    search_warning_message: str | None = None
    state_last_nsu: int | None = None
    state_next_nsu: int | None = None


@dataclass
class NfseBatchScan:
    """Telemetry for a single distribution batch."""

    all_documents: list[NfseRemoteDocument]
    filtered_documents: list[NfseRemoteDocument]
    min_issue_date: datetime | None = None
    max_issue_date: datetime | None = None
    adn_documents_received: int = 0
    filtered_out_by_direction: int = 0
    filtered_out_by_date: int = 0
    filtered_out_by_search: int = 0


@dataclass
class NfseBatchProgress:
    """Progress snapshot emitted after each successful HTTP 200 batch."""

    batch_number: int
    batch_documents: int
    last_nsu: int
    next_nsu: int
    batch_date_min: datetime | None = None
    batch_date_max: datetime | None = None
    documents_read: int = 0
    documents_in_period: int = 0


@dataclass
class NfseNsuLookupResult:
    """Represent a direct GET /DFe/{NSU} lookup result."""

    requested_nsu: int
    resolved_nsu: int
    document: NfseRemoteDocument | None


class NfseClient:
    """Fetch NFS-e documents from mock data or the official national APIs."""

    ABUSE_BLOCK_SECONDS = 3600
    MIN_BATCH_PAUSE_MS = 1200
    SEARCH_EXPANSION_OFFSETS = (-50_000, 50_000, -250_000, 250_000)
    SEARCH_CONTINUATION_MAX_ATTEMPTS = 2
    YEAR_BASE_NSU_HINTS = {
        2026: 350_000_000_000_000,
        2025: 200_000_000_000_000,
        2024: 100_000_000_000_000,
        2023: 50_000_000_000_000,
    }

    OFFICIAL_DOCS_URLS = {
        "homologacao": "https://adn.producaorestrita.nfse.gov.br/contribuintes/docs/index.html",
        "producao": "https://adn.nfse.gov.br/contribuintes/docs/index.html",
    }
    OFFICIAL_BASE_URLS = {
        "homologacao": "https://adn.producaorestrita.nfse.gov.br/contribuintes",
        "producao": "https://adn.nfse.gov.br/contribuintes",
    }
    DANFSE_BASE_URLS = {
        "homologacao": "https://adn.producaorestrita.nfse.gov.br/danfse",
        "producao": "https://adn.nfse.gov.br/danfse",
    }
    SEFIN_BASE_URLS = {
        "homologacao": "https://sefin.producaorestrita.nfse.gov.br/API/SefinNacional",
        "producao": "https://sefin.nfse.gov.br/SefinNacional",
    }

    def __init__(
        self,
        *,
        use_mock: bool | None = None,
        environment: str | None = None,
        company_cnpj: str | None = None,
    ) -> None:
        self.use_mock = settings.use_mock_sefaz if use_mock is None else use_mock
        self.environment = environment or settings.sefaz_env
        self.company_cnpj = clean_cnpj(company_cnpj or settings.company_cnpj or "12345678000195")
        self.api_base_url = settings.get_nfse_distribution_base_url(self.environment)
        self.danfse_base_url = settings.get_nfse_danfse_base_url(self.environment)
        self.sefin_base_url = self.SEFIN_BASE_URLS[self.environment]
        self.api_token = (getattr(settings, "nfse_api_token", "") or "").strip()
        self.pdf_official_url_template = (getattr(settings, "nfse_pdf_official_url_template", "") or "").strip()
        self.timeout_seconds = int(getattr(settings, "nfse_api_timeout_seconds", 30) or 30)
        self.max_batches = max(1, int(getattr(settings, "nfse_real_max_batches", 25) or 25))
        self.manual_search_min_batches = max(
            1,
            int(getattr(settings, "nfse_manual_search_min_batches", 100) or 100),
        )
        self.max_docs_per_run = max(1, int(getattr(settings, "nfse_real_max_docs_per_run", 5) or 5))
        self.max_empty_filter_batches = max(
            1,
            int(getattr(settings, "nfse_max_empty_filter_batches", 5) or 5),
        )
        self.stop_after_batches_past_period = max(
            1,
            int(getattr(settings, "nfse_real_stop_after_batches_past_period", 3) or 3),
        )
        configured_batch_pause_ms = max(0, int(getattr(settings, "nfse_real_batch_pause_ms", 0) or 0))
        if self.use_mock or os.getenv("NFE_DOWNLOADER_TESTING", "").lower() == "1":
            self.batch_pause_ms = configured_batch_pause_ms
        else:
            self.batch_pause_ms = max(self.MIN_BATCH_PAUSE_MS, configured_batch_pause_ms)
        self.default_start_nsu = settings.get_nfse_base_nsu()
        self.stop_after_first_match = bool(getattr(settings, "nfse_stop_after_first_match", False))
        self.search_mode = str(getattr(settings, "nfse_search_mode", "cursor") or "cursor").strip().lower()
        self.smart_search_max_calls = max(1, int(getattr(settings, "nfse_smart_search_max_calls", 15) or 15))
        self.rate_limit_default_seconds = max(
            1,
            int(getattr(settings, "nfse_rate_limit_default_seconds", 600) or 600),
        )
        self.max_auto_retry_after_seconds = 0
        self.transient_retry_attempts = max(1, int(getattr(settings, "nfse_transient_retry_attempts", 2) or 2))
        self.transient_retry_base_seconds = max(
            1,
            int(getattr(settings, "nfse_transient_retry_base_seconds", 2) or 2),
        )
        self.cert_handler = CertificateHandler(settings)

    @property
    def docs_url(self) -> str:
        return self.OFFICIAL_DOCS_URLS.get(self.environment, self.OFFICIAL_DOCS_URLS["homologacao"])

    @property
    def service_label(self) -> str:
        if self.use_mock:
            return "Mock local de NFS-e"
        return f"API oficial ADN Contribuinte em {self.api_base_url}"

    async def list_documents(
        self,
        *,
        query_type: str,
        date_from: date,
        date_to: date,
        search_text: str | None = None,
        start_nsu: int | None = None,
        max_batches: int | None = None,
        progress_callback: Callable[[NfseBatchProgress], None] | None = None,
    ) -> NfseFetchResult:
        """Return NFS-e documents for the chosen filters."""
        normalized_type = normalize_nfse_query_type(query_type)
        if self.use_mock:
            mock_documents = self._filter_mock_documents(
                query_type=normalized_type,
                date_from=date_from,
                date_to=date_to,
                search_text=search_text,
            )
            return NfseFetchResult(
                documents=mock_documents,
                start_nsu=0,
                end_nsu=0,
                batches_processed=1,
                integration_status="mock",
                documents_read=len(mock_documents),
                docs_in_period=len(mock_documents),
                next_nsu=0,
                stop_reason="mock_catalog_filtered",
                api_documents_found=bool(mock_documents),
                overall_date_min=min((doc.issue_date for doc in mock_documents), default=None),
                overall_date_max=max((doc.issue_date for doc in mock_documents), default=None),
                matching_documents_found=len(mock_documents),
                adn_documents_received=len(mock_documents),
            )

        return await self._list_documents_from_real_adapter(
            query_type=normalized_type,
            date_from=date_from,
            date_to=date_to,
            search_text=search_text,
            start_nsu=start_nsu,
            max_batches=max_batches,
            progress_callback=progress_callback,
        )

    async def download_xml_by_access_key(self, access_key: str) -> str | None:
        """Fallback lookup by access key through the official SEFIN API."""
        if self.use_mock or not access_key:
            return None
        return await asyncio.to_thread(self._download_xml_by_access_key_sync, access_key)

    async def get_dfe_by_nsu(self, nsu: int) -> NfseNsuLookupResult | None:
        """Direct GET /DFe/{NSU} used by smart search before the linear batch scan."""
        if self.use_mock:
            return None
        return await asyncio.to_thread(self._get_dfe_by_nsu_sync, int(max(0, nsu)))

    async def get_nsu_for_date(self, target_date: date) -> int:
        """Estimate the best NSU starting point for a target date using binary search."""
        if self.use_mock:
            return 0

        try:
            max_lookup = await asyncio.wait_for(self.get_dfe_by_nsu(999_999_999_999_999), timeout=3)
            if max_lookup is None or max_lookup.document is None:
                raise NfseClientError("Nao foi possivel descobrir o NSU maximo atual.")

            nsu_max = max(0, max_lookup.resolved_nsu)
            logger.info(
                "Smart search: nsu_max resolvido=%s data=%s endpoint=%s/DFe/{NSU}",
                nsu_max,
                max_lookup.document.issue_date.date(),
                self.api_base_url,
            )

            low = 0
            high = nsu_max
            calls = 0
            max_calls = self.smart_search_max_calls

            while high - low > 1000 and calls < max_calls:
                mid = (low + high) // 2
                lookup = await self.get_dfe_by_nsu(mid)
                calls += 1

                if lookup is None or lookup.document is None:
                    logger.warning(
                        "Binary search NSU: mid=%s -> data=None [%s/%s]",
                        mid,
                        calls,
                        max_calls,
                    )
                    return 0

                doc_date = lookup.document.issue_date.date()
                logger.info(
                    "Binary search NSU: mid=%s -> data=%s [%s/%s]",
                    mid,
                    doc_date,
                    calls,
                    max_calls,
                )
                if doc_date < target_date:
                    low = mid
                else:
                    high = mid

            estimated_nsu = max(0, low - 500)
            logger.info("Binary search concluido: NSU estimado=%s em %s chamadas", estimated_nsu, calls)
            return estimated_nsu
        except (asyncio.TimeoutError, NfseRateLimitError):
            fallback_nsu = self._resolve_base_nsu_for_year(target_date.year)
            if fallback_nsu > 0:
                logger.warning("Binary search indisponivel (429). Usando NSU base=%s", fallback_nsu)
            return fallback_nsu
        except Exception as exc:
            logger.warning("Binary search falhou: %s - usando NSU do state", exc, exc_info=True)
            return 0

    def _resolve_base_nsu_for_year(self, year: int) -> int:
        configured = settings.get_nfse_base_nsu()
        if configured > 0:
            return configured
        if year in self.YEAR_BASE_NSU_HINTS:
            return self.YEAR_BASE_NSU_HINTS[year]
        eligible_years = [candidate for candidate in self.YEAR_BASE_NSU_HINTS if candidate <= year]
        if eligible_years:
            return self.YEAR_BASE_NSU_HINTS[max(eligible_years)]
        return 0

    async def download_pdf_by_access_key(self, access_key: str) -> bytes | None:
        """Try documented-or-configured official DANFSe candidates before falling back locally."""
        if self.use_mock or not access_key:
            return None
        return await asyncio.to_thread(self._download_pdf_by_access_key_sync, access_key)

    async def download_public_portal_pdf_by_access_key(self, access_key: str) -> bytes | None:
        """The public portal does not expose a raw-access-key PDF URL that can be used directly here."""
        if not access_key:
            return None
        logger.info(
            "Estrategia B nao aplicada para a chave %s: o portal publico da NFS-e usa uma chave tokenizada "
            "na URL de impressao/download; a chave bruta de 44 digitos retorna 404 e nao ha endpoint REST "
            "publico documentado para download direto do DANFSe.",
            access_key,
        )
        return None

    def _download_pdf_by_access_key_sync(self, access_key: str) -> bytes | None:
        tested_urls = self._build_official_pdf_candidate_urls(access_key)
        if not tested_urls:
            logger.warning("Estrategia A sem candidatos configurados para a chave %s.", access_key)
            return None

        try:
            with self.cert_handler.temporary_cert_tuple() as cert_tuple:
                for url in tested_urls:
                    logger.info("Tentando estrategia A de PDF oficial. chave=%s endpoint_testado=%s", access_key, url)
                    try:
                        response = self._perform_get_request(
                            session=None,
                            url=url,
                            params=None,
                            cert_tuple=cert_tuple,
                            operation_label="download_pdf_nfse",
                            request_error_message="Falha ao consultar o PDF oficial da NFS-e.",
                            headers=self._build_pdf_headers(),
                        )
                    except NfseRateLimitError:
                        raise
                    except NfseAuthenticationError:
                        raise
                    except NfseClientError as exc:
                        logger.warning("Falha ao consultar endpoint candidato de PDF oficial. endpoint=%s erro=%s", url, exc)
                        continue

                    content_type = (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                    payload = response.content or b""
                    logger.info(
                        "Resposta de PDF oficial recebida. access_key=%s url=%s status=%s content_type=%s",
                        access_key,
                        url,
                        response.status_code,
                        content_type or "ausente",
                    )

                    if response.status_code == 404:
                        logger.warning(
                            "DANFSe not found at official endpoint for access_key=%s. Document may not be registered on the national portal yet.",
                            access_key,
                        )
                        continue
                    if response.status_code in {401, 403, 496}:
                        logger.warning(
                            "mTLS certificate rejected or not authorized for access_key=%s. Check certificate validity and CNPJ binding.",
                            access_key,
                        )
                        continue
                    if response.status_code >= 400:
                        logger.warning(
                            "Endpoint candidato de PDF oficial respondeu erro HTTP. endpoint=%s status=%s",
                            url,
                            response.status_code,
                        )
                        continue

                    if response.status_code == 200 and content_type != "application/pdf":
                        logger.warning(
                            "Unexpected Content-Type=%s for access_key=%s. First 200 bytes: %s",
                            content_type or "ausente",
                            access_key,
                            payload[:200],
                        )
                        continue

                    if not payload.startswith(b"%PDF"):
                        logger.warning(
                            "Endpoint candidato de PDF oficial respondeu sem PDF binario. endpoint=%s content_type=%s",
                            url,
                            content_type,
                        )
                        continue

                    return payload
        except RuntimeError as exc:
            if isinstance(exc, NfseClientError):
                raise
            raise self._build_runtime_certificate_error(exc, operation_label="download_pdf_nfse") from exc

        logger.warning(
            "Nenhum endpoint candidato da estrategia A retornou DANFSe oficial para a chave %s. "
            "Nenhum PDF oficial sera salvo se o fallback local estiver desabilitado.",
            access_key,
        )
        return None

    def _get_dfe_by_nsu_sync(self, nsu: int) -> NfseNsuLookupResult | None:
        validation = self.cert_handler.validate()
        if not validation["ok"]:
            raise NfseAuthenticationError(validation["message"])
        if not self.api_base_url:
            raise NfseConfigurationError("O endpoint oficial da NFS-e nao esta configurado.")

        url = f"{self.api_base_url}/DFe/{nsu}"
        params = {"cnpjConsulta": self.company_cnpj}
        logger.info("Consulta direta por NSU preparada. endpoint=%s nsu=%s", url, nsu)

        try:
            with self.cert_handler.temporary_cert_tuple() as cert_tuple:
                response = self._perform_get_request(
                    session=None,
                    url=url,
                    params=params,
                    cert_tuple=cert_tuple,
                    operation_label="consulta_dfe_por_nsu",
                    request_error_message="Falha ao consultar o DF-e por NSU.",
                    headers=self._build_headers(),
                )
        except RuntimeError as exc:
            if isinstance(exc, NfseClientError):
                raise
            raise self._build_runtime_certificate_error(exc, operation_label="consulta_dfe_por_nsu") from exc

        if response.status_code == 404:
            return None
        if response.status_code in {401, 403, 496}:
            raise NfseAuthenticationError("Falha de autenticacao ao consultar o DF-e por NSU.")
        if response.status_code >= 500:
            raise NfseClientError(f"A API oficial da NFS-e respondeu com erro {response.status_code}.")

        try:
            payload = response.json()
        except ValueError as exc:
            raise NfseClientError("A API oficial da NFS-e retornou um conteudo inesperado na consulta por NSU.") from exc

        self._raise_if_rate_limited_from_payload(url=url, payload=payload)
        item = self._extract_single_dfe_item(payload)
        if item is None:
            return None

        document = self._parse_distribution_document(item)
        resolved_nsu = int(item.get("NSU") or nsu or 0)
        return NfseNsuLookupResult(
            requested_nsu=nsu,
            resolved_nsu=resolved_nsu,
            document=document,
        )

    def _build_official_pdf_candidate_urls(self, access_key: str) -> list[str]:
        """Build the explicit candidate URLs tested for strategy A."""
        configured_template = self.pdf_official_url_template.strip()
        if configured_template:
            return [configured_template.format(access_key=access_key)]
        return [f"{self.danfse_base_url}/{access_key}"]

    @staticmethod
    def _extract_single_dfe_item(payload: dict[str, Any]) -> dict[str, Any] | None:
        if isinstance(payload.get("LoteDFe"), list) and payload["LoteDFe"]:
            return payload["LoteDFe"][0]
        if isinstance(payload.get("DFe"), dict):
            return payload["DFe"]
        if payload.get("ArquivoXml") or payload.get("arquivoXml"):
            candidate = dict(payload)
            if "ArquivoXml" not in candidate and "arquivoXml" in candidate:
                candidate["ArquivoXml"] = candidate["arquivoXml"]
            if "NSU" not in candidate and payload.get("nsu") is not None:
                candidate["NSU"] = payload["nsu"]
            return candidate
        return None

    async def _list_documents_from_real_adapter(
        self,
        *,
        query_type: str,
        date_from: date,
        date_to: date,
        search_text: str | None,
        start_nsu: int | None,
        max_batches: int | None,
        progress_callback: Callable[[NfseBatchProgress], None] | None = None,
    ) -> NfseFetchResult:
        if not self.company_cnpj:
            raise NfseAuthenticationError(
                "Certificado invalido ou CNPJ do contribuinte nao foi identificado para a consulta de NFS-e."
            )
        if not self.api_base_url:
            raise NfseConfigurationError("O endpoint oficial da NFS-e nao esta configurado.")

        validation = self.cert_handler.validate()
        if not validation["ok"]:
            raise NfseAuthenticationError(validation["message"])

        effective_start_nsu = max(0, int(start_nsu or 0))
        if max_batches is None:
            effective_max_batches = max(1, int(self.max_batches or 1))
        else:
            effective_max_batches = max(1, int(max_batches))
        search_attempts: list[dict[str, Any]] = []
        search_plan: list[tuple[int, str]] = [(effective_start_nsu, "requested_start_nsu")]
        estimated_start_nsu = 0

        if self.search_mode == "smart":
            try:
                estimated_start_nsu = max(0, int(await self.get_nsu_for_date(date_from)))
            except NfseClientError:
                raise
            except Exception as exc:
                logger.warning(
                    "Falha ao estimar NSU inicial para o periodo %s..%s. Erro=%s",
                    date_from,
                    date_to,
                    exc,
                    exc_info=True,
                )
                estimated_start_nsu = 0

            if estimated_start_nsu > 0:
                search_plan = [(estimated_start_nsu, "date_estimate")]
                self._append_search_start(
                    search_plan,
                    start_nsu=effective_start_nsu,
                    reason="requested_start_nsu",
                )

            anchor_nsu = estimated_start_nsu or effective_start_nsu or self._resolve_base_nsu_for_year(date_from.year)
            for offset in self.SEARCH_EXPANSION_OFFSETS:
                self._append_search_start(
                    search_plan,
                    start_nsu=max(0, anchor_nsu + offset),
                    reason=f"search_expansion_{offset:+d}",
                )

        primary_result: NfseFetchResult | None = None
        chosen_result: NfseFetchResult | None = None

        continuation_attempts_added = 0

        for attempt_number, (attempt_start_nsu, attempt_reason) in enumerate(search_plan, start=1):
            if attempt_number > 1 and primary_result is not None and not self._should_expand_search(
                primary_result=primary_result,
                chosen_result=chosen_result or primary_result,
            ):
                break

            logger.info(
                "Tentativa ADN %s preparada. tipo=%s periodo=%s..%s start_nsu=%s origem=%s max_batches=%s",
                attempt_number,
                query_type,
                date_from,
                date_to,
                attempt_start_nsu,
                attempt_reason,
                effective_max_batches,
            )

            result = await asyncio.to_thread(
                self._fetch_distribution_batches_sync,
                query_type,
                date_from,
                date_to,
                search_text,
                attempt_start_nsu,
                effective_max_batches,
                progress_callback if attempt_number == 1 else None,
            )
            result.search_attempts = []

            attempt_payload = {
                "attempt": attempt_number,
                "reason": attempt_reason,
                "query_type": query_type,
                "date_from": date_from.isoformat(),
                "date_to": date_to.isoformat(),
                "start_nsu": attempt_start_nsu,
                "end_nsu": result.end_nsu or result.last_nsu,
                "next_nsu": result.next_nsu,
                "batches_processed": result.batches_processed,
                "stop_reason": result.stop_reason,
                "reached_end": result.reached_end,
                "api_documents_found": result.api_documents_found,
                "documents_received_from_adn": result.adn_documents_received,
                "documents_read": result.documents_read,
                "docs_in_period": result.docs_in_period,
                "filtered_out_by_direction": result.filtered_out_by_direction,
                "filtered_out_by_date": result.filtered_out_by_date,
                "filtered_out_by_search": result.filtered_out_by_search,
                "batch_date_min": result.overall_date_min.isoformat() if result.overall_date_min else None,
                "batch_date_max": result.overall_date_max.isoformat() if result.overall_date_max else None,
                "adn_statuses": list(result.adn_statuses),
            }
            search_attempts.append(attempt_payload)

            if (
                result.docs_in_period == 0
                and result.api_documents_found
                and result.overall_date_max is not None
                and result.overall_date_max.date() < date_from
                and continuation_attempts_added < self.SEARCH_CONTINUATION_MAX_ATTEMPTS
            ):
                continuation_attempts_added += 1
                search_plan.insert(
                    attempt_number,
                    (
                        int(result.next_nsu or (result.last_nsu + 1)),
                        f"period_not_reached_continuation_{continuation_attempts_added}",
                    ),
                )

            logger.info(
                "Tentativa ADN %s concluida. origem=%s start_nsu=%s end_nsu=%s batches=%s stop_reason=%s "
                "reached_end=%s api_docs=%s docs_periodo=%s statuses=%s",
                attempt_number,
                attempt_reason,
                attempt_start_nsu,
                result.end_nsu or result.last_nsu,
                result.batches_processed,
                result.stop_reason,
                result.reached_end,
                result.api_documents_found,
                result.docs_in_period,
                result.adn_statuses,
            )

            if (
                result.stop_reason == "api_no_documents"
                and not result.api_documents_found
                and attempt_reason == "requested_start_nsu"
                and attempt_start_nsu > 0
            ):
                primary_result = primary_result or result
                chosen_result = chosen_result or result
                logger.info(
                    "Busca ADN encerrada sem expansao: o NSU solicitado %s nao retornou documentos. "
                    "Evita tentativas vizinhas que aumentam risco de rate limit.",
                    attempt_start_nsu,
                )
                break

            if primary_result is None:
                primary_result = result
                chosen_result = result
            elif chosen_result is None or self._is_better_search_result(result, chosen_result):
                chosen_result = result

            if result.docs_in_period > 0:
                chosen_result = result
                break

        final_result = chosen_result or primary_result
        if final_result is None:
            final_result = NfseFetchResult(documents=[], start_nsu=effective_start_nsu, next_nsu=effective_start_nsu)

        final_result.search_attempts = search_attempts
        final_result.state_last_nsu = final_result.last_nsu
        final_result.state_next_nsu = final_result.next_nsu

        if primary_result is not None and primary_result.last_nsu > final_result.last_nsu:
            primary_cursor_was_stale = (
                primary_result.stop_reason == "api_no_documents"
                and not primary_result.api_documents_found
                and final_result.api_documents_found
            )
            if not primary_cursor_was_stale:
                final_result.state_last_nsu = primary_result.last_nsu
                final_result.state_next_nsu = primary_result.next_nsu

        warning_code, warning_message = self._resolve_search_warning(
            attempts=search_attempts,
            final_result=final_result,
        )
        final_result.search_warning_code = warning_code
        final_result.search_warning_message = warning_message
        return final_result

    @staticmethod
    def _append_search_start(search_plan: list[tuple[int, str]], *, start_nsu: int, reason: str) -> None:
        candidate = max(0, int(start_nsu))
        for planned_nsu, _ in search_plan:
            if planned_nsu == candidate:
                return
        search_plan.append((candidate, reason))

    @staticmethod
    def _is_better_search_result(candidate: NfseFetchResult, current: NfseFetchResult) -> bool:
        candidate_score = (
            1 if candidate.docs_in_period > 0 else 0,
            candidate.docs_in_period,
            1 if candidate.api_documents_found else 0,
            candidate.documents_read,
            1 if candidate.reached_end else 0,
            candidate.batches_processed,
        )
        current_score = (
            1 if current.docs_in_period > 0 else 0,
            current.docs_in_period,
            1 if current.api_documents_found else 0,
            current.documents_read,
            1 if current.reached_end else 0,
            current.batches_processed,
        )
        return candidate_score > current_score

    @staticmethod
    def _should_expand_search(*, primary_result: NfseFetchResult, chosen_result: NfseFetchResult) -> bool:
        if chosen_result.docs_in_period > 0:
            return False
        if primary_result.stop_reason in {"max_empty_filter_batches_reached", "period_surpassed"}:
            return True
        if primary_result.stop_reason == "api_no_documents" and not primary_result.api_documents_found:
            return True
        if chosen_result.api_documents_found and chosen_result.docs_in_period == 0:
            return True
        return False

    @staticmethod
    def _resolve_search_warning(
        *,
        attempts: list[dict[str, Any]],
        final_result: NfseFetchResult,
    ) -> tuple[str | None, str | None]:
        if final_result.docs_in_period > 0 or not attempts:
            return None, None

        attempts_with_api_docs = [attempt for attempt in attempts if attempt.get("api_documents_found")]
        primary_attempt = attempts[0]

        if not attempts_with_api_docs and all(attempt.get("stop_reason") == "api_no_documents" for attempt in attempts):
            return None, None

        if (
            primary_attempt.get("stop_reason") == "api_no_documents"
            and int(primary_attempt.get("batches_processed") or 0) <= 1
            and attempts_with_api_docs
        ):
            return (
                "NSU_ESTIMATION_MISS",
                "A primeira janela de NSU nao encontrou documentos, mas tentativas adicionais localizaram lotes fora da janela filtrada. "
                "O ponto inicial estimado para a busca provavelmente estava deslocado.",
            )

        if any(attempt.get("stop_reason") in {"max_empty_filter_batches_reached", "period_surpassed"} for attempt in attempts):
            return (
                "EARLY_STOP_CONDITION",
                "A busca expandiu a janela de NSU, mas uma condicao de parada encerrou a varredura antes de confirmar a ausencia de documentos no periodo solicitado.",
            )

        if attempts_with_api_docs:
            return (
                "SEARCH_WINDOW_TOO_NARROW",
                "A ADN retornou documentos em tentativas vizinhas, mas nenhum lote expandido confirmou documentos dentro da janela solicitada. "
                "A busca provavelmente ainda precisa de uma janela de NSU mais ampla.",
            )

        return None, None

    def _fetch_distribution_batches_sync(
        self,
        query_type: str,
        date_from: date,
        date_to: date,
        search_text: str | None,
        start_nsu: int,
        max_batches: int,
        progress_callback: Callable[[NfseBatchProgress], None] | None = None,
    ) -> NfseFetchResult:
        collected_documents: list[NfseRemoteDocument] = []
        warnings: list[str] = []
        next_nsu = max(0, start_nsu)
        last_nsu = next_nsu
        batches_processed = 0
        reached_end = False
        documents_read = 0
        empty_filter_batches = 0
        api_documents_found = False
        period_overshot = False
        stop_reason = "max_batches_reached"
        latest_batch_min: datetime | None = None
        latest_batch_max: datetime | None = None
        overall_date_min: datetime | None = None
        overall_date_max: datetime | None = None
        documents_outside_period = 0
        matching_documents_found = 0
        batches_past_period = 0
        documents_received_from_adn = 0
        filtered_out_by_direction = 0
        filtered_out_by_date = 0
        filtered_out_by_search = 0
        adn_statuses: list[str] = []

        logger.info(
            "Consulta real ADN preparada. endpoint=%s autenticacao=mTLS-ICP-Brasil tipo=%s periodo=%s..%s "
            "cnpjConsulta=%s start_nsu=%s max_batches=%s max_docs_per_run=%s max_empty_filter_batches=%s "
            "stop_after_first_match=%s estrategia_tipo=post_filter_por_papel_xml request_direction_param=%s",
            self.api_base_url,
            query_type,
            date_from,
            date_to,
            self.company_cnpj,
            start_nsu,
            max_batches,
            self.max_docs_per_run,
            self.max_empty_filter_batches,
            self.stop_after_first_match,
            False,
        )

        try:
            with self.cert_handler.temporary_cert_tuple() as cert_tuple:
                session = requests.Session()
                session.headers.update(self._build_headers())

                for _ in range(max_batches):
                    batches_processed += 1
                    payload = self._request_distribution_batch(session, cert_tuple, next_nsu)
                    status = payload.get("StatusProcessamento")
                    http_status = int(payload.get("_http_status") or 0)
                    alerts = self._normalize_messages(payload.get("Alertas"))
                    errors = self._normalize_messages(payload.get("Erros"))
                    warnings.extend(alerts)
                    adn_statuses.append(f"{status or 'SEM_STATUS'}@{http_status or 'NA'}")

                    if status == "REJEICAO":
                        details = " | ".join(errors or alerts) or "A API de distribuicao retornou rejeicao."
                        raise NfseClientError(details)

                    batch_documents = payload.get("LoteDFe") or []
                    if status == "NENHUM_DOCUMENTO_LOCALIZADO" or not batch_documents:
                        reached_end = True
                        stop_reason = "api_no_documents"
                        logger.info(
                            "Nenhum documento encontrado na distribuicao NFS-e. status=%s http_status=%s nsu=%s lotes_tentados=%s",
                            status,
                            http_status or "NA",
                            next_nsu,
                            batches_processed,
                        )
                        break

                    batch_scan = self._scan_distribution_batch(
                        batch_documents=batch_documents,
                        expected_query_type=query_type,
                        date_from=date_from,
                        date_to=date_to,
                        search_text=search_text,
                        warnings=warnings,
                    )
                    batch_total = len(batch_scan.all_documents)
                    batch_filtered = list(batch_scan.filtered_documents)
                    api_documents_found = api_documents_found or bool(batch_total)
                    documents_read += batch_total
                    documents_received_from_adn += batch_scan.adn_documents_received
                    filtered_out_by_direction += batch_scan.filtered_out_by_direction
                    filtered_out_by_date += batch_scan.filtered_out_by_date
                    filtered_out_by_search += batch_scan.filtered_out_by_search
                    documents_outside_period += batch_scan.filtered_out_by_date
                    latest_batch_min = batch_scan.min_issue_date
                    latest_batch_max = batch_scan.max_issue_date
                    overall_date_min = self._merge_min_datetime(overall_date_min, batch_scan.min_issue_date)
                    overall_date_max = self._merge_max_datetime(overall_date_max, batch_scan.max_issue_date)

                    if batch_filtered:
                        matching_documents_found += len(batch_filtered)
                        if self.stop_after_first_match:
                            collected_documents.extend(batch_filtered[:1])
                            stop_reason = "first_match_found"
                        else:
                            collected_documents.extend(batch_filtered)
                            stop_reason = "matching_documents_found"
                        empty_filter_batches = 0
                    else:
                        if batch_scan.max_issue_date and batch_scan.max_issue_date.date() < date_from:
                            logger.info(
                                "Lote ainda nao alcancou o periodo desejado; a busca incremental continuara. lote=%s intervalo_lote=%s..%s",
                                batches_processed,
                                batch_scan.min_issue_date,
                                batch_scan.max_issue_date,
                            )
                        else:
                            empty_filter_batches += 1

                    batch_fully_after_period = bool(batch_scan.min_issue_date and batch_scan.min_issue_date.date() > date_to)
                    if batch_fully_after_period:
                        period_overshot = True
                        if not batch_filtered:
                            batches_past_period += 1
                    else:
                        batches_past_period = 0

                    if batch_scan.max_issue_date and batch_scan.max_issue_date.date() < date_from:
                        logger.info(
                            "Lote ainda contem documentos anteriores ao periodo desejado. lote=%s intervalo_lote=%s..%s",
                            batches_processed,
                            batch_scan.min_issue_date,
                            batch_scan.max_issue_date,
                        )

                    last_nsu = max(last_nsu, max(int(item.get("NSU") or 0) for item in batch_documents))
                    next_nsu = last_nsu + 1

                    if progress_callback is not None:
                        progress_callback(
                            NfseBatchProgress(
                                batch_number=batches_processed,
                                batch_documents=batch_total,
                                last_nsu=last_nsu,
                                next_nsu=next_nsu,
                                batch_date_min=batch_scan.min_issue_date,
                                batch_date_max=batch_scan.max_issue_date,
                                documents_read=documents_read,
                                documents_in_period=matching_documents_found,
                            )
                        )

                    logger.info(
                        "Lote ADN processado. lote=%s status=%s http_status=%s documentos_adn=%s documentos_nfse=%s "
                        "documentos_filtrados=%s fora_tipo=%s fora_periodo=%s fora_busca=%s intervalo_datas=%s..%s "
                        "empty_filter_batches=%s docs_lidos_total=%s last_nsu=%s next_nsu=%s",
                        batches_processed,
                        status,
                        http_status or "NA",
                        batch_scan.adn_documents_received,
                        batch_total,
                        len(batch_filtered),
                        batch_scan.filtered_out_by_direction,
                        batch_scan.filtered_out_by_date,
                        batch_scan.filtered_out_by_search,
                        batch_scan.min_issue_date,
                        batch_scan.max_issue_date,
                        empty_filter_batches,
                        documents_read,
                        last_nsu,
                        next_nsu,
                    )

                    if batches_past_period >= self.stop_after_batches_past_period:
                        stop_reason = "period_surpassed"
                        logger.info(
                            "Execucao real interrompida apos %s lotes consecutivos alem do periodo solicitado. lote=%s intervalo_lote=%s..%s",
                            batches_past_period,
                            batches_processed,
                            batch_scan.min_issue_date,
                            batch_scan.max_issue_date,
                        )
                        break

                    if self.stop_after_first_match and batch_filtered:
                        logger.info("Busca operacional encerrada no primeiro documento compativel encontrado.")
                        break

                    if empty_filter_batches >= self.max_empty_filter_batches:
                        stop_reason = "max_empty_filter_batches_reached"
                        logger.info(
                            "Busca incremental encerrada pelo limite de lotes sem aderencia ao periodo. "
                            "empty_filter_batches=%s limite=%s",
                            empty_filter_batches,
                            self.max_empty_filter_batches,
                        )
                        break

                    if self.batch_pause_ms > 0 and batches_processed < max_batches:
                        pause_seconds = self.batch_pause_ms / 1000
                        logger.info(
                            "Aguardando %s segundos antes do proximo lote para respeitar limite da API oficial.",
                            pause_seconds,
                        )
                        time_module.sleep(self.batch_pause_ms / 1000)
        except RuntimeError as exc:
            if isinstance(exc, NfseClientError):
                raise
            raise self._build_runtime_certificate_error(exc, operation_label="distribuicao_nfs_e") from exc

        if collected_documents and stop_reason == "max_batches_reached":
            stop_reason = "matching_documents_found"
        if not api_documents_found and stop_reason == "max_batches_reached":
            stop_reason = "api_no_documents"
        if api_documents_found and not collected_documents and stop_reason == "max_batches_reached":
            stop_reason = "docs_outside_period"

        return NfseFetchResult(
            documents=collected_documents,
            start_nsu=start_nsu,
            end_nsu=last_nsu,
            batches_processed=batches_processed,
            last_nsu=last_nsu,
            next_nsu=next_nsu,
            reached_end=reached_end,
            warnings=warnings,
            integration_status="real_official_distribution",
            documents_read=documents_read,
            docs_in_period=matching_documents_found,
            empty_filter_batches=empty_filter_batches,
            stop_reason=stop_reason,
            api_documents_found=api_documents_found,
            period_overshot=period_overshot,
            batch_date_min=latest_batch_min,
            batch_date_max=latest_batch_max,
            overall_date_min=overall_date_min,
            overall_date_max=overall_date_max,
            documents_outside_period=documents_outside_period,
            matching_documents_found=matching_documents_found,
            adn_documents_received=documents_received_from_adn,
            filtered_out_by_direction=filtered_out_by_direction,
            filtered_out_by_date=filtered_out_by_date,
            filtered_out_by_search=filtered_out_by_search,
            adn_statuses=adn_statuses,
        )

    def _request_distribution_batch(
        self,
        session: requests.Session,
        cert_tuple: tuple[str, str],
        nsu: int,
    ) -> dict[str, Any]:
        url = f"{self.api_base_url}/DFe/{nsu}"
        params = {"lote": "true", "cnpjConsulta": self.company_cnpj}
        response = self._perform_get_request(
            session=session,
            url=url,
            params=params,
            cert_tuple=cert_tuple,
            operation_label="distribuicao_nfs_e",
            request_error_message="Nao foi possivel comunicar com o servico oficial de distribuicao NFS-e.",
        )

        if response.status_code in {401, 403, 496}:
            raise NfseAuthenticationError(
                "Falha de autenticacao no servico NFS-e. Verifique certificado, cadeia ICP-Brasil e autorizacao.",
                error_code="AUTH_ERROR",
                details={
                    "endpoint": url,
                    "http_status": response.status_code,
                    "response_snippet": self._response_snippet(response),
                },
            )
        if response.status_code >= 500:
            raise NfseClientError(
                f"A API oficial da NFS-e respondeu com erro {response.status_code}.",
                error_code="API_HTTP_ERROR",
                details={
                    "endpoint": url,
                    "http_status": response.status_code,
                    "response_snippet": self._response_snippet(response),
                },
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise NfseClientError(
                "A API oficial da NFS-e retornou um conteudo inesperado.",
                error_code="API_PARSE_ERROR",
                details={
                    "endpoint": url,
                    "http_status": response.status_code,
                    "response_snippet": self._response_snippet(response),
                },
            ) from exc

        self._raise_if_rate_limited_from_payload(url=url, payload=payload)
        payload["_http_status"] = response.status_code
        payload["_requested_nsu"] = nsu
        payload["_response_endpoint"] = url
        return payload

    def _scan_distribution_batch(
        self,
        *,
        batch_documents: list[dict[str, Any]],
        expected_query_type: str,
        date_from: date,
        date_to: date,
        search_text: str | None,
        warnings: list[str],
    ) -> NfseBatchScan:
        search = (search_text or "").strip().lower()
        all_documents: list[NfseRemoteDocument] = []
        filtered_documents: list[NfseRemoteDocument] = []
        received_detected = 0
        emitted_detected = 0
        adn_documents_received = 0
        filtered_out_by_direction = 0
        filtered_out_by_date = 0
        filtered_out_by_search = 0

        for item in batch_documents:
            if item.get("TipoDocumento") != "NFSE":
                continue
            adn_documents_received += 1

            try:
                document = self._parse_distribution_document(item)
            except Exception as exc:
                warning = f"Falha ao interpretar o NSU {item.get('NSU')}: {exc}"
                warnings.append(warning)
                logger.warning(warning)
                continue

            all_documents.append(document)
            if document.query_type == "recebidas":
                received_detected += 1
            elif document.query_type == "emitidas":
                emitted_detected += 1

            if document.query_type != expected_query_type:
                filtered_out_by_direction += 1
                logger.info(
                    "Documento NSU=%s ignorado por tipo. esperado=%s detectado=%s cnpj_consulta=%s prestador=%s tomador=%s intermediario=%s motivo=%s",
                    item.get("NSU"),
                    expected_query_type,
                    document.query_type,
                    self.company_cnpj,
                    document.issuer_cnpj,
                    document.recipient_cnpj,
                    document.intermediary_cnpj,
                    document.classification_reason,
                )
                continue
            issue_day = document.issue_date.date()
            if issue_day < date_from or issue_day > date_to:
                filtered_out_by_date += 1
                logger.info(
                    "Documento NSU=%s ignorado por periodo. emissao=%s periodo=%s..%s cnpj_consulta=%s",
                    item.get("NSU"),
                    issue_day,
                    date_from,
                    date_to,
                    self.company_cnpj,
                )
                continue
            if search and not self._matches_search(document, search):
                filtered_out_by_search += 1
                logger.info(
                    "Documento NSU=%s ignorado por termo de busca. termo=%s numero=%s prestador=%s tomador=%s",
                    item.get("NSU"),
                    search,
                    document.number,
                    document.issuer_name,
                    document.recipient_name,
                )
                continue

            filtered_documents.append(document)

        min_issue_date = min((doc.issue_date for doc in all_documents), default=None)
        max_issue_date = max((doc.issue_date for doc in all_documents), default=None)
        logger.info(
            "Lote classificado. cnpj_consulta=%s documentos_adn=%s recebidas_detectadas=%s emitidas_detectadas=%s "
            "filtradas=%s fora_tipo=%s fora_periodo=%s fora_busca=%s intervalo=%s..%s",
            self.company_cnpj,
            adn_documents_received,
            received_detected,
            emitted_detected,
            len(filtered_documents),
            filtered_out_by_direction,
            filtered_out_by_date,
            filtered_out_by_search,
            min_issue_date,
            max_issue_date,
        )
        return NfseBatchScan(
            all_documents=all_documents,
            filtered_documents=filtered_documents,
            min_issue_date=min_issue_date,
            max_issue_date=max_issue_date,
            adn_documents_received=adn_documents_received,
            filtered_out_by_direction=filtered_out_by_direction,
            filtered_out_by_date=filtered_out_by_date,
            filtered_out_by_search=filtered_out_by_search,
        )

    def _parse_distribution_document(self, item: dict[str, Any]) -> NfseRemoteDocument:
        raw_value = item.get("ArquivoXml") or ""
        try:
            zipped_content = base64.b64decode(raw_value)
            xml_content = gzip.decompress(zipped_content).decode("utf-8", errors="replace")
        except Exception as exc:
            raise NfseClientError(f"Falha ao descompactar XML do NSU {item.get('NSU')}.") from exc

        xml_root = etree.fromstring(xml_content.encode("utf-8"))
        access_key = (
            item.get("ChaveAcesso")
            or self._find_text(xml_root, "chNFSe")
            or self._find_text(xml_root, "chDFe")
            or self._find_attribute(xml_root, "infNFSe", "Id")
            or self._find_attribute(xml_root, "infDFe", "Id")
        )
        issue_date = self._parse_issue_date(
            self._first_available_text(
                xml_root,
                "infNFSe/dhEmi",
                "DPS/infDPS/dhEmi",
                "dhEmi",
                "dCompet",
                "dhProc",
                "DataEmissao",
            )
        )
        issuer_cnpj = clean_cnpj(
            self._first_available_text(
                xml_root,
                "infNFSe/prest/CNPJ",
                "DPS/infDPS/prest/CNPJ",
                "Prestador/Cnpj",
                "PrestadorServico/IdentificacaoPrestador/Cnpj",
                "emit/CNPJ",
                "emitente/CNPJ",
            )
            or ""
        ) or None
        issuer_name = self._first_available_text(
            xml_root,
            "infNFSe/prest/xNome",
            "DPS/infDPS/prest/xNome",
            "Prestador/RazaoSocial",
            "PrestadorServico/RazaoSocial",
            "emit/xNome",
            "emitente/xNome",
        )
        recipient_cnpj = clean_cnpj(
            self._first_available_text(
                xml_root,
                "infNFSe/toma/CNPJ",
                "DPS/infDPS/toma/CNPJ",
                "toma/CNPJ",
                "tomador/CNPJ",
                "dest/CNPJ",
                "Destinatario/Cnpj",
                "Tomador/Cnpj",
                "TomadorServico/IdentificacaoTomador/CpfCnpj/Cnpj",
            )
            or ""
        ) or None
        recipient_name = self._first_available_text(
            xml_root,
            "infNFSe/toma/xNome",
            "DPS/infDPS/toma/xNome",
            "toma/xNome",
            "tomador/xNome",
            "dest/xNome",
            "Destinatario/RazaoSocial",
            "Tomador/RazaoSocial",
            "TomadorServico/RazaoSocial",
        )
        intermediary_cnpj = clean_cnpj(
            self._first_available_text(
                xml_root,
                "infNFSe/interm/CNPJ",
                "DPS/infDPS/interm/CNPJ",
                "interm/CNPJ",
                "intermediario/CNPJ",
                "Intermediario/Cnpj",
            )
            or ""
        ) or None
        intermediary_name = self._first_available_text(
            xml_root,
            "infNFSe/interm/xNome",
            "DPS/infDPS/interm/xNome",
            "interm/xNome",
            "intermediario/xNome",
            "Intermediario/RazaoSocial",
        )
        number = (
            self._find_text(xml_root, "nNFSe")
            or self._find_text(xml_root, "nDFSe")
            or self._find_text(xml_root, "nDPS")
            or str(item.get("NSU") or "")
        )
        series = self._find_text(xml_root, "serie")
        query_type, classification_reason = self._classify_query_type(
            issuer_cnpj=issuer_cnpj,
            recipient_cnpj=recipient_cnpj,
            intermediary_cnpj=intermediary_cnpj,
        )
        service_value = self._first_available_text(
            xml_root,
            "vServ",
            "ValorServicos",
            "Valores/ValorServicos",
            "valores/vServPrest",
            "vLiq",
        )
        city = self._first_available_text(
            xml_root,
            "xMun",
            "cLocIncid",
            "Servico/MunicipioIncidencia",
            "OrgaoGerador/Municipio",
        )
        competence = self._first_available_text(xml_root, "dCompet", "Competencia")
        document_id = access_key or f"NFSE-NSU-{item.get('NSU')}"
        logger.info(
            "Documento NSU=%s chave=%s classificado. cnpj_consulta=%s cnpj_prestador=%s cnpj_tomador=%s cnpj_intermediario=%s classificacao=%s motivo=%s",
            item.get("NSU"),
            access_key,
            self.company_cnpj,
            issuer_cnpj,
            recipient_cnpj,
            intermediary_cnpj,
            query_type,
            classification_reason,
        )

        return NfseRemoteDocument(
            document_id=document_id,
            number=number,
            series=series,
            issue_date=issue_date,
            query_type=query_type,
            issuer_name=issuer_name,
            issuer_cnpj=issuer_cnpj,
            recipient_name=recipient_name,
            recipient_cnpj=recipient_cnpj,
            access_key=access_key,
            xml_content=xml_content,
            pdf_content=None,
            nsu=int(item.get("NSU") or 0),
            document_source="ADN_DFE",
            intermediary_cnpj=intermediary_cnpj,
            intermediary_name=intermediary_name,
            service_value=service_value,
            city=city,
            competence=competence,
            classification_reason=classification_reason,
        )

    def _download_xml_by_access_key_sync(self, access_key: str) -> str | None:
        validation = self.cert_handler.validate()
        if not validation["ok"]:
            raise NfseAuthenticationError(validation["message"])
        if not self.sefin_base_url:
            raise NfseConfigurationError("O endpoint oficial para consulta individual de XML nao esta configurado.")

        url = f"{self.sefin_base_url}/nfse/{access_key}"
        logger.info("Consulta individual de XML por chave preparada. endpoint=%s chave=%s", url, access_key)

        try:
            with self.cert_handler.temporary_cert_tuple() as cert_tuple:
                response = self._perform_get_request(
                    session=None,
                    url=url,
                    params=None,
                    cert_tuple=cert_tuple,
                    operation_label="download_xml_nfse",
                    request_error_message="Falha ao consultar o XML individual da NFS-e.",
                    headers=self._build_headers(),
                )
        except RuntimeError as exc:
            if isinstance(exc, NfseClientError):
                raise
            raise self._build_runtime_certificate_error(exc, operation_label="download_xml_nfse") from exc

        if response.status_code == 404:
            return None
        if response.status_code in {401, 403, 496}:
            raise NfseAuthenticationError("Falha de autenticacao ao consultar a NFS-e por chave de acesso.")
        if response.status_code >= 400:
            raise NfseClientError(f"Falha ao consultar a NFS-e por chave. HTTP {response.status_code}.")

        try:
            payload = response.json()
        except ValueError:
            payload = None

        if isinstance(payload, dict):
            possible_value = payload.get("ArquivoXml") or payload.get("arquivoXml")
            if possible_value:
                try:
                    zipped_content = base64.b64decode(possible_value)
                    return gzip.decompress(zipped_content).decode("utf-8", errors="replace")
                except Exception:
                    return str(possible_value)

        return response.text or None

    def _perform_get_request(
        self,
        *,
        session: requests.Session | None,
        url: str,
        params: dict[str, str] | None,
        cert_tuple: tuple[str, str],
        operation_label: str,
        request_error_message: str,
        headers: dict[str, str] | None = None,
    ) -> requests.Response:
        request_headers = headers or self._build_headers()

        for attempt in range(1, self.transient_retry_attempts + 1):
            cert_state = self._cert_tuple_state(cert_tuple)
            logger.info(
                "Chamada HTTP NFS-e preparada. operacao=%s endpoint=%s params=%s tentativa=%s/%s cert_path=%s key_path=%s",
                operation_label,
                url,
                params,
                attempt,
                self.transient_retry_attempts,
                cert_state["cert_path"],
                cert_state["key_path"],
            )

            try:
                self._ensure_cert_tuple_ready(cert_tuple, operation_label=operation_label, url=url)
                if session is not None:
                    response = session.get(
                        url,
                        params=params,
                        cert=cert_tuple,
                        timeout=(20, self.timeout_seconds),
                    )
                else:
                    response = requests.get(
                        url,
                        params=params,
                        cert=cert_tuple,
                        headers=request_headers,
                        timeout=(20, self.timeout_seconds),
                    )
            except requests.exceptions.SSLError as exc:
                logger.error(
                    "Falha SSL/mTLS na chamada NFS-e. operacao=%s endpoint=%s tentativa=%s/%s erro=%s cert_path=%s key_path=%s exists(cert)=%s exists(key)=%s",
                    operation_label,
                    url,
                    attempt,
                    self.transient_retry_attempts,
                    exc,
                    cert_state["cert_path"],
                    cert_state["key_path"],
                    cert_state["cert_exists"],
                    cert_state["key_exists"],
                    exc_info=True,
                )
                raise NfseSslError(
                    "Falha SSL/mTLS ao consultar o servico oficial da NFS-e.",
                    error_code="SSL_ERROR",
                    details={
                        "endpoint": url,
                        "operation": operation_label,
                        "technical_message": str(exc),
                        **cert_state,
                    },
                ) from exc
            except FileNotFoundError as exc:
                logger.error(
                    "Arquivo runtime do certificado nao foi encontrado durante a chamada NFS-e. operacao=%s endpoint=%s tentativa=%s/%s erro=%s cert_path=%s key_path=%s exists(cert)=%s exists(key)=%s",
                    operation_label,
                    url,
                    attempt,
                    self.transient_retry_attempts,
                    exc,
                    cert_state["cert_path"],
                    cert_state["key_path"],
                    cert_state["cert_exists"],
                    cert_state["key_exists"],
                    exc_info=True,
                )
                raise NfseSslError(
                    "Falha ao acessar os arquivos runtime do certificado para a conexao mTLS.",
                    error_code="SSL_ERROR",
                    details={
                        "endpoint": url,
                        "operation": operation_label,
                        "technical_message": str(exc),
                        **cert_state,
                    },
                ) from exc
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt >= self.transient_retry_attempts:
                    logger.error(
                        "Falha transitoria esgotou as tentativas. operacao=%s endpoint=%s tentativa=%s/%s erro=%s cert_path=%s key_path=%s exists(cert)=%s exists(key)=%s",
                        operation_label,
                        url,
                        attempt,
                        self.transient_retry_attempts,
                        exc,
                        cert_state["cert_path"],
                        cert_state["key_path"],
                        cert_state["cert_exists"],
                        cert_state["key_exists"],
                        exc_info=True,
                    )
                    raise NfseClientError(
                        request_error_message,
                        error_code="API_HTTP_ERROR",
                        details={
                            "endpoint": url,
                            "operation": operation_label,
                            "technical_message": str(exc),
                            **cert_state,
                        },
                    ) from exc

                backoff_seconds = self.transient_retry_base_seconds * (2 ** (attempt - 1))
                logger.warning(
                    "Falha transitoria na chamada NFS-e. operacao=%s endpoint=%s tentativa=%s/%s backoff=%ss erro=%s cert_path=%s key_path=%s exists(cert)=%s exists(key)=%s",
                    operation_label,
                    url,
                    attempt,
                    self.transient_retry_attempts,
                    backoff_seconds,
                    exc,
                    cert_state["cert_path"],
                    cert_state["key_path"],
                    cert_state["cert_exists"],
                    cert_state["key_exists"],
                )
                time_module.sleep(backoff_seconds)
                continue
            except requests.RequestException as exc:
                response = getattr(exc, "response", None)
                raise NfseClientError(
                    request_error_message,
                    error_code="API_HTTP_ERROR",
                        details={
                            "endpoint": url,
                            "operation": operation_label,
                            "technical_message": str(exc),
                            "http_status": getattr(response, "status_code", None),
                            "response_snippet": self._response_snippet(response),
                            **cert_state,
                        },
                    ) from exc

            retry_after_header = response.headers.get("Retry-After")
            logger.info(
                "Resposta HTTP NFS-e recebida. operacao=%s endpoint=%s status_http=%s retry_after=%s tentativa=%s",
                operation_label,
                url,
                response.status_code,
                retry_after_header,
                attempt,
            )

            if response.status_code == 429:
                retry_after_seconds = self._resolve_retry_after_seconds(retry_after_header)
                blocked_until = db_now() + timedelta(seconds=retry_after_seconds)
                logger.warning(
                    "Rate limit NFS-e identificado. operacao=%s endpoint=%s retry_after=%s segundos_espera=%s "
                    "bloqueado_ate=%s",
                    operation_label,
                    url,
                    retry_after_header,
                    retry_after_seconds,
                    blocked_until,
                )
                raise NfseRateLimitError(
                    endpoint=url,
                    blocked_until=blocked_until,
                    retry_after_seconds=retry_after_seconds,
                    retry_after_header=retry_after_header,
                )

            return response

        raise NfseClientError(request_error_message)

    @staticmethod
    def _response_snippet(response: requests.Response | None, *, limit: int = 300) -> str | None:
        if response is None:
            return None
        try:
            content = (response.text or "").strip()
        except Exception:
            return None
        if not content:
            return None
        return content[:limit]

    def _build_runtime_certificate_error(self, exc: RuntimeError, *, operation_label: str) -> NfseSslError:
        runtime_state = self.cert_handler.validate_runtime_certificate_files(rebuild_if_missing=False)
        return NfseSslError(
            "Falha SSL/mTLS ao acessar a API oficial da NFS-e.",
            error_code="SSL_ERROR",
            details={
                "operation": operation_label,
                "technical_message": str(exc),
                "runtime_cert_dir": runtime_state.get("runtime_dir"),
                "cert_path": runtime_state.get("cert_path"),
                "key_path": runtime_state.get("key_path"),
                "cert_exists": runtime_state.get("cert_exists"),
                "key_exists": runtime_state.get("key_exists"),
                "cert_readable": runtime_state.get("cert_readable"),
                "key_readable": runtime_state.get("key_readable"),
            },
        )

    @staticmethod
    def _ensure_cert_tuple_ready(cert_tuple: tuple[str, str], *, operation_label: str, url: str) -> None:
        missing = [path for path in cert_tuple if not Path(path).exists()]
        if not missing:
            return
        cert_state = NfseClient._cert_tuple_state(cert_tuple)
        raise NfseSslError(
            "Arquivos runtime do certificado nao estao disponiveis para a conexao mTLS.",
            error_code="SSL_ERROR",
            details={
                "endpoint": url,
                "operation": operation_label,
                "missing_cert_files": missing,
                **cert_state,
            },
        )

    @staticmethod
    def _cert_tuple_state(cert_tuple: tuple[str, str]) -> dict[str, object]:
        cert_path = Path(cert_tuple[0]).resolve()
        key_path = Path(cert_tuple[1]).resolve()
        return {
            "cert_path": str(cert_path),
            "key_path": str(key_path),
            "cert_exists": cert_path.exists(),
            "key_exists": key_path.exists(),
        }

    def _build_headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.api_token:
            headers["Authorization"] = f"Bearer {self.api_token}"
        return headers

    def _build_pdf_headers(self) -> dict[str, str]:
        headers = {"Accept": "application/pdf, application/octet-stream, application/json"}
        if self.api_token:
            headers["Authorization"] = f"Bearer {self.api_token}"
        return headers

    def _resolve_retry_after_seconds(self, value: str | None) -> int:
        parsed_seconds = self._parse_retry_after_seconds(value)
        if parsed_seconds is not None and parsed_seconds > 0:
            return parsed_seconds
        return self.rate_limit_default_seconds

    def _raise_if_rate_limited_from_payload(self, *, url: str, payload: dict[str, Any]) -> None:
        messages = self._normalize_messages(payload.get("Alertas")) + self._normalize_messages(payload.get("Erros"))
        joined = " | ".join(messages).lower()
        abuse_detected = any("656" in message for message in messages) or "consumo indevido" in joined
        rate_limit_detected = ("limite" in joined and "aguarde" in joined) or abuse_detected
        if not rate_limit_detected:
            return

        blocked_until = self._extract_blocked_until_from_messages(
            messages,
            default_seconds=self.ABUSE_BLOCK_SECONDS if abuse_detected else None,
        )
        retry_after_seconds = max(1, int((blocked_until - db_now()).total_seconds()))
        raise NfseRateLimitError(
            endpoint=url,
            blocked_until=blocked_until,
            retry_after_seconds=retry_after_seconds,
            retry_after_header=None,
        )

    def _extract_blocked_until_from_messages(
        self,
        messages: list[str],
        *,
        default_seconds: int | None = None,
    ) -> datetime:
        combined = " ".join(messages)
        match = re.search(r"(\d{1,2}:\d{2})(?:[:h](\d{2}))?", combined)
        if not match:
            fallback_seconds = default_seconds or self.rate_limit_default_seconds
            return db_now() + timedelta(seconds=fallback_seconds)

        hour, minute = match.group(1).split(":")
        second = match.group(2) or "00"
        now = db_now()
        blocked_until = now.replace(hour=int(hour), minute=int(minute), second=int(second), microsecond=0)
        if blocked_until <= now:
            blocked_until += timedelta(days=1)
        return blocked_until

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
    def _parse_retry_after_seconds(value: str | None) -> int | None:
        candidate = str(value or "").strip()
        if not candidate:
            return None

        if candidate.isdigit():
            return max(1, int(candidate))

        try:
            parsed = parsedate_to_datetime(candidate)
        except (TypeError, ValueError, IndexError):
            return None

        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)

        delta_seconds = (parsed - datetime.now(timezone.utc)).total_seconds()
        if delta_seconds <= 0:
            return 1
        return max(1, math.ceil(delta_seconds))

    def _classify_query_type(
        self,
        *,
        issuer_cnpj: str | None,
        recipient_cnpj: str | None,
        intermediary_cnpj: str | None,
    ) -> tuple[str, str]:
        issuer = issuer_cnpj or ""
        recipient = recipient_cnpj or ""
        intermediary = intermediary_cnpj or ""

        if issuer == self.company_cnpj:
            return "emitidas", "cnpj_consulta_encontrado_como_prestador"
        if recipient == self.company_cnpj:
            return "recebidas", "cnpj_consulta_encontrado_como_tomador"
        if intermediary == self.company_cnpj:
            return "recebidas", "cnpj_consulta_encontrado_como_intermediario"
        return "indefinido", "cnpj_consulta_nao_encontrado_nos_papeis_principais"

    @staticmethod
    def _find_attribute(xml_root, tag_name: str, attribute_name: str) -> str | None:
        nodes = xml_root.xpath(f".//*[local-name()='{tag_name}']")
        if not nodes:
            return None
        value = nodes[0].get(attribute_name)
        return value.strip() if value else None

    @staticmethod
    def _find_text(xml_root, expression: str) -> str | None:
        if expression.endswith("/@Id"):
            tag_name = expression.split("/@", 1)[0]
            nodes = xml_root.xpath(f".//*[local-name()='{tag_name}']")
            if not nodes:
                return None
            return nodes[0].get("Id")

        tag_name = expression.split("/")[-1]
        nodes = xml_root.xpath(f".//*[local-name()='{tag_name}']")
        if not nodes:
            return None
        text = nodes[0].text
        return text.strip() if text else None

    @staticmethod
    def _find_text_by_path(xml_root, expression: str) -> str | None:
        parts = [part for part in expression.split("/") if part]
        if not parts:
            return None
        if len(parts) == 1:
            return NfseClient._find_text(xml_root, parts[0])

        xpath = ".//" + "/".join(f"*[local-name()='{part}']" for part in parts)
        nodes = xml_root.xpath(xpath)
        if not nodes:
            return None
        text = nodes[0].text
        return text.strip() if text else None

    def _first_available_text(self, xml_root, *expressions: str) -> str | None:
        for expression in expressions:
            value = self._find_text_by_path(xml_root, expression) if "/" in expression else self._find_text(xml_root, expression)
            if value:
                return value
        return None

    @staticmethod
    def _normalize_messages(messages: Any) -> list[str]:
        normalized: list[str] = []
        if not isinstance(messages, list):
            return normalized
        for item in messages:
            if not isinstance(item, dict):
                continue
            text = item.get("Descricao") or item.get("Complemento") or item.get("Codigo")
            if text:
                normalized.append(str(text))
        return normalized

    @staticmethod
    def _parse_issue_date(value: Any) -> datetime:
        try:
            local_timezone = ZoneInfo(getattr(settings, "timezone", "America/Sao_Paulo"))
        except Exception:
            local_timezone = None
        if isinstance(value, datetime):
            if value.tzinfo is not None and local_timezone is not None:
                return value.astimezone(local_timezone).replace(tzinfo=None)
            return value.replace(tzinfo=None)
        if isinstance(value, date):
            return datetime.combine(value, time(hour=9))

        candidate = str(value or "").strip()
        if not candidate:
            return datetime.combine(date.today(), time(hour=9))

        normalized = candidate.replace("Z", "+00:00")
        for parser in (datetime.fromisoformat,):
            try:
                parsed = parser(normalized)
                if parsed.tzinfo is not None and local_timezone is not None:
                    return parsed.astimezone(local_timezone).replace(tzinfo=None)
                return parsed.replace(tzinfo=None)
            except ValueError:
                continue

        for pattern in ("%d/%m/%Y", "%Y-%m-%d"):
            try:
                return datetime.combine(datetime.strptime(candidate, pattern).date(), time(hour=9))
            except ValueError:
                continue

        return datetime.combine(date.today(), time(hour=9))

    def _filter_mock_documents(
        self,
        *,
        query_type: str,
        date_from: date,
        date_to: date,
        search_text: str | None,
    ) -> list[NfseRemoteDocument]:
        catalog = self._build_mock_catalog()
        search = (search_text or "").strip().lower()
        results: list[NfseRemoteDocument] = []

        for document in catalog:
            if document.query_type != query_type:
                continue
            issue_day = document.issue_date.date()
            if issue_day < date_from or issue_day > date_to:
                continue
            if search and not self._matches_search(document, search):
                continue
            results.append(document)

        return sorted(results, key=lambda item: item.issue_date, reverse=True)

    def _build_mock_catalog(self) -> list[NfseRemoteDocument]:
        company_cnpj = self.company_cnpj or "12345678000195"
        today = date.today()
        catalog: list[NfseRemoteDocument] = []

        entries = [
            ("recebidas", 1, "Alpha Facilities", "44000111000101", "Limpeza predial mensal"),
            ("recebidas", 3, "Beta Tech Support", "55000111000102", "Suporte de TI presencial"),
            ("recebidas", 5, "Gamma Contabil", "66000111000103", "Servicos contabeis"),
            ("recebidas", 8, "Delta Consultoria", "77000111000104", "Consultoria operacional"),
            ("recebidas", 12, "Omega Manutencao", "88000111000105", "Manutencao preventiva"),
            ("recebidas", 19, "Atlas Marketing", "99000111000106", "Campanha institucional"),
            ("recebidas", 27, "Prime Servicos", "12000111000107", "Terceirizacao de servicos"),
            ("emitidas", 2, "Cliente Horizonte", "11000222000191", "Licenca de software"),
            ("emitidas", 6, "Cliente Aurora", "22000222000192", "Implementacao de sistema"),
            ("emitidas", 9, "Cliente Boreal", "33000222000193", "Treinamento operacional"),
            ("emitidas", 16, "Cliente Prisma", "44000222000194", "Pacote mensal de suporte"),
            ("emitidas", 24, "Cliente Veredas", "55000222000195", "Relatorio especializado"),
        ]

        for index, (entry_type, days_ago, counterparty_name, counterparty_cnpj, service_description) in enumerate(
            entries,
            start=1,
        ):
            issue_day = today - timedelta(days=days_ago)
            issue_date = datetime.combine(issue_day, time(hour=9, minute=(index * 7) % 60))
            number = f"{9800 + index}"
            series = "A1"

            if entry_type == "recebidas":
                issuer_name = counterparty_name
                issuer_cnpj = counterparty_cnpj
                recipient_name = settings.app_name
                recipient_cnpj = company_cnpj
            else:
                issuer_name = settings.app_name
                issuer_cnpj = company_cnpj
                recipient_name = counterparty_name
                recipient_cnpj = counterparty_cnpj

            access_key = self._build_access_key(issue_day, index)
            document_id = f"NFSE-{issue_day:%Y%m%d}-{index:04d}"
            xml_content = self._build_mock_xml(
                document_id=document_id,
                access_key=access_key,
                number=number,
                series=series,
                issue_day=issue_day,
                entry_type=entry_type,
                issuer_name=issuer_name,
                issuer_cnpj=issuer_cnpj,
                recipient_name=recipient_name,
                recipient_cnpj=recipient_cnpj,
                service_description=service_description,
            )
            pdf_content = self._build_mock_pdf(
                number=number,
                entry_type=entry_type,
                issuer_name=issuer_name,
                recipient_name=recipient_name,
            )

            catalog.append(
                NfseRemoteDocument(
                    document_id=document_id,
                    number=number,
                    series=series,
                    issue_date=issue_date,
                    query_type=entry_type,
                    issuer_name=issuer_name,
                    issuer_cnpj=issuer_cnpj,
                    recipient_name=recipient_name,
                    recipient_cnpj=recipient_cnpj,
                    access_key=access_key,
                    xml_content=xml_content,
                    pdf_content=pdf_content,
                    nsu=index,
                    document_source="MOCK",
                )
            )

        return catalog

    @staticmethod
    def _matches_search(document: NfseRemoteDocument, search: str) -> bool:
        haystacks = (
            document.access_key,
            document.number,
            document.series,
            document.issuer_name,
            document.issuer_cnpj,
            document.recipient_name,
            document.recipient_cnpj,
            document.document_id,
        )
        return any(search in str(value or "").lower() for value in haystacks)

    @staticmethod
    def _build_access_key(issue_day: date, index: int) -> str:
        digits = f"{issue_day:%Y%m%d}{index:04d}12345678000195{9800 + index:09d}"
        return digits[:44].ljust(44, "0")

    @staticmethod
    def _build_mock_xml(
        *,
        document_id: str,
        access_key: str,
        number: str,
        series: str,
        issue_day: date,
        entry_type: str,
        issuer_name: str,
        issuer_cnpj: str,
        recipient_name: str,
        recipient_cnpj: str,
        service_description: str,
    ) -> str:
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<Nfse>
  <Identificacao id="{document_id}">
    <Numero>{number}</Numero>
    <Serie>{series}</Serie>
    <Chave>{access_key}</Chave>
    <Tipo>{entry_type}</Tipo>
    <DataEmissao>{issue_day:%Y-%m-%d}</DataEmissao>
  </Identificacao>
  <Prestador>
    <Cnpj>{issuer_cnpj}</Cnpj>
    <RazaoSocial>{issuer_name}</RazaoSocial>
  </Prestador>
  <Tomador>
    <Cnpj>{recipient_cnpj}</Cnpj>
    <RazaoSocial>{recipient_name}</RazaoSocial>
  </Tomador>
  <Servico>
    <Discriminacao>{service_description}</Discriminacao>
    <ValorServicos>1250.00</ValorServicos>
  </Servico>
</Nfse>
"""

    @staticmethod
    def _build_mock_pdf(*, number: str, entry_type: str, issuer_name: str, recipient_name: str) -> bytes:
        from io import BytesIO

        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas

        buffer = BytesIO()
        pdf = canvas.Canvas(buffer, pagesize=A4)
        pdf.setTitle(f"NFS-e {number} {entry_type}")
        pdf.setFillColorRGB(0, 0, 0)
        pdf.setFont("Helvetica-Bold", 16)
        pdf.drawString(48, 790, "DANFSe / Representacao simplificada da NFS-e")
        pdf.setFont("Helvetica", 11)
        pdf.drawString(48, 762, f"NFS-e {number} {entry_type}")
        pdf.drawString(48, 738, "PDF gerado localmente a partir do XML oficial")
        pdf.drawString(48, 714, f"Prestador: {issuer_name}")
        pdf.drawString(48, 690, f"Tomador: {recipient_name}")
        pdf.showPage()
        pdf.save()
        return buffer.getvalue()

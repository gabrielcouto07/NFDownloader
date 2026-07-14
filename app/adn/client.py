"""Isolated, no-retry client for the official ADN distribution API."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Protocol
from urllib.parse import urlencode, urlsplit

from app.adn.config import AdnClientConfig
from app.adn.exceptions import (
    AdnAuthenticationError,
    AdnCertificateError,
    AdnConfigurationError,
    AdnRateLimitError,
    AdnRejectionError,
    AdnTimeoutError,
    AdnUnavailableError,
    AdnUnexpectedResponseError,
)
from app.adn.models import (
    AdnBatchResponse,
    AdnDocumentItem,
    AdnDocumentType,
    AdnMessage,
    ProcessingStatus,
)
from app.certificate.models import normalize_tax_id
from app.certificate.windows_store import CertificateHttpResponse, WindowsTransportError


logger = logging.getLogger(__name__)


class CertificateTransport(Protocol):
    def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout_seconds: int = 30,
    ) -> CertificateHttpResponse: ...


class AdnDistributionClient:
    def __init__(self, config: AdnClientConfig, transport: CertificateTransport):
        self.config = config
        self.transport = transport
        try:
            self.config.validate()
        except ValueError as exc:
            raise AdnConfigurationError(str(exc)) from exc

    def fetch_batch(
        self,
        requested_nsu: int,
        *,
        company_cnpj: str | None = None,
        batch_mode: bool = True,
    ) -> AdnBatchResponse:
        if not isinstance(requested_nsu, int) or requested_nsu < 0:
            raise AdnConfigurationError("O cursor técnico informado é inválido.")
        parameters: dict[str, str] = {"lote": "true" if batch_mode else "false"}
        cnpj = normalize_tax_id(company_cnpj)
        if cnpj:
            parameters["cnpjConsulta"] = cnpj
        url = f"{self.config.base_url}/DFe/{requested_nsu}?{urlencode(parameters)}"
        self._validate_url(url)
        logger.info("Consultando um lote no endpoint oficial ADN (%s).", self.config.environment.value)
        try:
            response = self.transport.get(
                url,
                headers={"Accept": "application/json"},
                timeout_seconds=self.config.timeout_seconds,
            )
        except TimeoutError as exc:
            raise AdnTimeoutError("O serviço oficial excedeu o tempo limite.") from exc
        except WindowsTransportError as exc:
            if exc.code in {12044, 12185, 12186}:
                raise AdnCertificateError(
                    "O Windows não conseguiu usar o certificado selecionado."
                ) from exc
            raise AdnUnavailableError("Não foi possível acessar o serviço oficial.") from exc

        logger.info("Resposta ADN recebida: HTTP %s.", response.status_code)
        if response.status_code in {401, 403, 496}:
            raise AdnAuthenticationError("O serviço oficial recusou o certificado.")
        if response.status_code == 429:
            seconds = self._retry_after_seconds(response.headers.get("retry-after"))
            raise AdnRateLimitError(
                "O serviço oficial solicitou uma pausa.",
                blocked_until=datetime.now(timezone.utc) + timedelta(seconds=seconds),
                retry_after_seconds=seconds,
            )
        if response.status_code >= 500:
            raise AdnUnavailableError("O serviço oficial está temporariamente indisponível.")
        if response.status_code not in {200, 400, 404}:
            raise AdnUnexpectedResponseError(
                f"O serviço oficial respondeu com HTTP {response.status_code}."
            )

        payload = self._parse_json(response.body)
        parsed = self._parse_payload(
            payload,
            requested_nsu=requested_nsu,
            http_status=response.status_code,
            raw_payload=response.body,
        )
        terminal_empty = (
            parsed.processing_status == ProcessingStatus.NO_DOCUMENTS
            and not parsed.items
            and bool(parsed.errors)
            and all(message.code == "E2220" for message in parsed.errors)
        )
        if parsed.processing_status == ProcessingStatus.REJECTION or (
            parsed.errors and not terminal_empty
        ):
            codes = tuple(message.code for message in parsed.errors if message.code)
            raise AdnRejectionError(
                "A API oficial rejeitou a consulta" + (f" ({', '.join(codes)})" if codes else "") + ".",
                codes=codes,
                raw_payload=response.body,
                http_status=response.status_code,
            )
        return parsed

    def parse_batch_payload(
        self,
        content: bytes,
        *,
        requested_nsu: int,
        http_status: int = 200,
    ) -> AdnBatchResponse:
        """Rebuild a typed batch from a durable inbox payload without HTTP."""
        payload = self._parse_json(content)
        return self._parse_payload(
            payload,
            requested_nsu=requested_nsu,
            http_status=http_status,
            raw_payload=content,
        )

    def _validate_url(self, url: str) -> None:
        parsed = urlsplit(url)
        expected = urlsplit(self.config.base_url)
        if (
            parsed.scheme != "https"
            or parsed.hostname != expected.hostname
            or not parsed.path.startswith(expected.path.rstrip("/") + "/DFe/")
        ):
            raise AdnConfigurationError("O cliente bloqueou um domínio não oficial.")

    @staticmethod
    def _parse_json(content: bytes) -> dict[str, Any]:
        try:
            payload = json.loads(content.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AdnUnexpectedResponseError("A resposta oficial não contém JSON UTF-8 válido.") from exc
        if not isinstance(payload, dict):
            raise AdnUnexpectedResponseError("O formato da resposta oficial é inesperado.")
        return payload

    def _parse_payload(
        self,
        payload: dict[str, Any],
        *,
        requested_nsu: int,
        http_status: int,
        raw_payload: bytes,
    ) -> AdnBatchResponse:
        status_value = str(payload.get("StatusProcessamento") or "").upper()
        try:
            status = ProcessingStatus(status_value)
        except ValueError as exc:
            raise AdnUnexpectedResponseError(
                "StatusProcessamento ausente ou desconhecido."
            ) from exc
        raw_items = payload.get("LoteDFe") or []
        if not isinstance(raw_items, list):
            raise AdnUnexpectedResponseError("LoteDFe não é uma lista.")
        items: list[AdnDocumentItem] = []
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            raw_type = str(raw.get("TipoDocumento") or "NENHUM").upper()
            try:
                document_type = AdnDocumentType(raw_type)
            except ValueError:
                document_type = AdnDocumentType.UNSUPPORTED
            raw_nsu = raw.get("NSU")
            try:
                nsu = int(raw_nsu) if raw_nsu is not None else None
            except (TypeError, ValueError):
                nsu = None
            items.append(
                AdnDocumentItem(
                    nsu=nsu,
                    access_key=self._optional_text(raw.get("ChaveAcesso")),
                    document_type=document_type,
                    raw_document_type=raw_type,
                    event_type=self._optional_text(raw.get("TipoEvento")),
                    encoded_xml=self._optional_text(raw.get("ArquivoXml")),
                    generated_at=self._parse_datetime(raw.get("DataHoraGeracao")),
                )
            )
        return AdnBatchResponse(
            requested_nsu=requested_nsu,
            http_status=http_status,
            processing_status=status,
            items=tuple(items),
            alerts=self._parse_messages(payload.get("Alertas")),
            errors=self._parse_messages(payload.get("Erros")),
            environment=self._optional_text(payload.get("TipoAmbiente")),
            application_version=self._optional_text(payload.get("VersaoAplicativo")),
            processed_at=self._parse_datetime(payload.get("DataHoraProcessamento")),
            raw_payload=raw_payload,
        )

    @staticmethod
    def _parse_messages(value: Any) -> tuple[AdnMessage, ...]:
        if not isinstance(value, list):
            return ()
        return tuple(
            AdnMessage(
                code=AdnDistributionClient._optional_text(item.get("Codigo")),
                description=AdnDistributionClient._optional_text(item.get("Descricao")),
                complement=AdnDistributionClient._optional_text(item.get("Complemento")),
                parameters=tuple(str(entry) for entry in (item.get("Parametros") or [])),
            )
            for item in value
            if isinstance(item, dict)
        )

    @staticmethod
    def _parse_datetime(value: Any) -> datetime | None:
        candidate = str(value or "").strip()
        if not candidate:
            return None
        try:
            parsed = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

    @staticmethod
    def _optional_text(value: Any) -> str | None:
        candidate = str(value or "").strip()
        return candidate or None

    def _retry_after_seconds(self, value: str | None) -> int:
        candidate = str(value or "").strip()
        if candidate.isdigit():
            return max(1, int(candidate))
        if candidate:
            try:
                parsed = parsedate_to_datetime(candidate)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return max(1, int((parsed - datetime.now(timezone.utc)).total_seconds()))
            except (TypeError, ValueError, IndexError):
                pass
        return self.config.rate_limit_default_seconds

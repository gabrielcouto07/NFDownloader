"""Optional official DANFSe retrieval; XML processing never depends on it."""

from __future__ import annotations

import hashlib
import os
import uuid
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from urllib.parse import quote, urlsplit

from app.adn.client import CertificateTransport
from app.adn.config import AdnClientConfig
from app.catalog.document_repository import DocumentRepository
from app.catalog.models import CatalogDocument
from app.downloads.validator import validate_pdf_bytes, validate_pdf_file


class OfficialPdfStatus(str, Enum):
    AVAILABLE = "available"
    ALREADY_CACHED = "already_cached"
    UNAVAILABLE = "unavailable"
    NOT_SUPPORTED = "not_supported"
    AUTHENTICATION_ERROR = "authentication_error"
    RATE_LIMITED = "rate_limited"
    INVALID_RESPONSE = "invalid_response"


@dataclass(frozen=True)
class OfficialPdfResult:
    status: OfficialPdfStatus
    path: Path | None = None
    sha256: str | None = None
    http_status: int | None = None
    message: str | None = None


class OfficialPdfProvider:
    def __init__(
        self,
        config: AdnClientConfig,
        transport: CertificateTransport,
        documents: DocumentRepository,
        catalog_root: Path,
    ):
        self.config = config
        self.transport = transport
        self.documents = documents
        self.catalog_root = catalog_root

    def get(self, document: CatalogDocument) -> OfficialPdfResult:
        if document.official_pdf_cache_path:
            cached = Path(document.official_pdf_cache_path)
            validation = validate_pdf_file(cached)
            if validation.valid:
                return OfficialPdfResult(
                    OfficialPdfStatus.ALREADY_CACHED,
                    cached,
                    document.pdf_sha256 or self._sha256(cached.read_bytes()),
                )
        if not document.access_key:
            return OfficialPdfResult(
                OfficialPdfStatus.NOT_SUPPORTED,
                message="A nota não possui chave para consultar o PDF oficial.",
            )
        url = f"{self.config.danfse_base_url}/{quote(document.access_key, safe='')}"
        parsed = urlsplit(url)
        expected = urlsplit(self.config.danfse_base_url)
        if parsed.scheme != "https" or parsed.hostname != expected.hostname:
            return OfficialPdfResult(
                OfficialPdfStatus.NOT_SUPPORTED,
                message="Domínio de PDF não oficial bloqueado.",
            )
        try:
            response = self.transport.get(
                url,
                headers={"Accept": "application/pdf, application/octet-stream"},
                timeout_seconds=self.config.timeout_seconds,
            )
        except TimeoutError:
            return OfficialPdfResult(
                OfficialPdfStatus.UNAVAILABLE,
                message="O serviço oficial de PDF excedeu o tempo limite.",
            )
        except Exception:
            return OfficialPdfResult(
                OfficialPdfStatus.UNAVAILABLE,
                message="O serviço oficial de PDF não pôde ser acessado.",
            )
        if response.status_code in {401, 403, 496}:
            return OfficialPdfResult(
                OfficialPdfStatus.AUTHENTICATION_ERROR,
                http_status=response.status_code,
                message="O serviço de PDF recusou o certificado.",
            )
        if response.status_code == 429:
            return OfficialPdfResult(
                OfficialPdfStatus.RATE_LIMITED,
                http_status=429,
                message="O serviço oficial de PDF solicitou uma pausa.",
            )
        if response.status_code in {404, 410}:
            return OfficialPdfResult(
                OfficialPdfStatus.UNAVAILABLE,
                http_status=response.status_code,
                message="PDF oficial indisponível para esta nota.",
            )
        if response.status_code != 200:
            return OfficialPdfResult(
                OfficialPdfStatus.UNAVAILABLE,
                http_status=response.status_code,
                message="O serviço oficial não retornou o PDF.",
            )
        validation = validate_pdf_bytes(response.body)
        if not validation.valid:
            return OfficialPdfResult(
                OfficialPdfStatus.INVALID_RESPONSE,
                http_status=200,
                message=validation.reason,
            )
        digest = self._sha256(response.body)
        directory = (
            self.catalog_root
            / document.company_cnpj
            / document.environment
            / "pdf"
        )
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / f"{digest}.pdf"
        if not destination.exists():
            temporary = directory / f".tmp-{uuid.uuid4().hex[:8]}.part"
            try:
                with temporary.open("xb") as handle:
                    handle.write(response.body)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
        self.documents.update_pdf(document.id, str(destination), digest)
        return OfficialPdfResult(OfficialPdfStatus.AVAILABLE, destination, digest, 200)

    @staticmethod
    def _sha256(content: bytes) -> str:
        return hashlib.sha256(content).hexdigest()

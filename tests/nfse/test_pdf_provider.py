from datetime import date
from io import BytesIO
from pathlib import Path

from pypdf import PdfWriter

from app.adn.config import AdnClientConfig
from app.catalog.models import CatalogDocument
from app.certificate.windows_store import CertificateHttpResponse
from app.nfse.models import DocumentDirection
from app.nfse.pdf_provider import OfficialPdfProvider, OfficialPdfStatus
from app.persistence.database import LocalDatabase
from app.catalog.document_repository import DocumentRepository


def pdf_bytes() -> bytes:
    buffer = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(buffer)
    return buffer.getvalue()


def document(path: Path | None = None, *, key="KEY") -> CatalogDocument:
    return CatalogDocument(
        id=1,
        company_cnpj="00902087300013",
        environment="homologacao",
        nsu=1,
        access_key=key,
        document_number="10",
        series=None,
        issue_date=date(2026, 7, 13),
        generated_at=None,
        competence=None,
        direction=DocumentDirection.RECEIVED,
        issuer_cnpj="11222333000144",
        issuer_name="Prestador",
        recipient_cnpj="00902087300013",
        recipient_name="Tomador",
        intermediary_cnpj=None,
        intermediary_name=None,
        service_value=None,
        situation="ATIVA",
        is_cancelled=False,
        xml_cache_path=None,
        official_pdf_cache_path=str(path) if path else None,
        xml_sha256=None,
        pdf_sha256=None,
    )


class Transport:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self.body = body
        self.calls = 0

    def get(self, url, *, headers=None, timeout_seconds=30):
        self.calls += 1
        return CertificateHttpResponse(self.status, {}, self.body)


def provider(tmp_path: Path, transport: Transport) -> OfficialPdfProvider:
    db = LocalDatabase(tmp_path / "db.sqlite")
    db.initialize()
    return OfficialPdfProvider(
        AdnClientConfig.for_environment("homologacao"),
        transport,
        DocumentRepository(db),
        tmp_path / "catalog",
    )


def test_valid_official_pdf_is_cached(tmp_path: Path) -> None:
    transport = Transport(200, pdf_bytes())

    result = provider(tmp_path, transport).get(document())

    assert result.status == OfficialPdfStatus.AVAILABLE
    assert result.path and result.path.is_file()
    assert result.sha256


def test_cached_pdf_avoids_external_call(tmp_path: Path) -> None:
    cached = tmp_path / "cached.pdf"
    cached.write_bytes(pdf_bytes())
    transport = Transport(500, b"")

    result = provider(tmp_path, transport).get(document(cached))

    assert result.status == OfficialPdfStatus.ALREADY_CACHED
    assert transport.calls == 0


def test_unavailable_and_html_do_not_become_pdf(tmp_path: Path) -> None:
    unavailable = provider(tmp_path / "a", Transport(404, b"")).get(document())
    html = provider(tmp_path / "b", Transport(200, b"<html>erro</html>")).get(document())

    assert unavailable.status == OfficialPdfStatus.UNAVAILABLE
    assert html.status == OfficialPdfStatus.INVALID_RESPONSE


def test_missing_key_is_not_supported_without_call(tmp_path: Path) -> None:
    transport = Transport(200, pdf_bytes())

    result = provider(tmp_path, transport).get(document(key=None))

    assert result.status == OfficialPdfStatus.NOT_SUPPORTED
    assert transport.calls == 0

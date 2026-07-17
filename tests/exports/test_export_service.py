from datetime import date
from io import BytesIO
from pathlib import Path

from pypdf import PdfWriter

from app.catalog.models import CatalogDocument
from app.domain.enums import FileStatus
from app.exports.models import ExportOptions
from app.exports.service import ExportService
from app.nfse.models import DocumentDirection
from app.persistence.database import LocalDatabase


def make_pdf() -> bytes:
    buffer = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(buffer)
    return buffer.getvalue()


def document(xml: Path, pdf: Path | None, *, cancelled=False) -> CatalogDocument:
    return CatalogDocument(
        id=1,
        company_cnpj="00902087300013",
        environment="homologacao",
        nsu=1,
        access_key="KEY",
        document_number="123",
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
        situation="CANCELADA" if cancelled else "ATIVA",
        is_cancelled=cancelled,
        xml_cache_path=str(xml),
        official_pdf_cache_path=str(pdf) if pdf else None,
        xml_sha256=None,
        pdf_sha256=None,
    )


def build_export_case(tmp_path: Path):
    xml = tmp_path / "cache" / "source.xml"
    xml.parent.mkdir()
    xml.write_bytes(b"<NFSe><infNFSe><nNFSe>123</nNFSe></infNFSe></NFSe>")
    pdf = tmp_path / "cache" / "source.pdf"
    pdf.write_bytes(make_pdf())
    db = LocalDatabase(tmp_path / "db.sqlite")
    db.initialize()
    service = ExportService(db)
    options = ExportOptions(tmp_path / "destination", date(2026, 7, 1), date(2026, 7, 13))
    return xml, pdf, service, options


def test_exports_xml_and_pdf_atomically_in_default_structure(tmp_path: Path) -> None:
    xml, pdf, service, options = build_export_case(tmp_path)

    result = service.export((document(xml, pdf),), formats=("xml", "pdf"), options=options)

    assert result.saved == 2
    paths = [item.path for item in result.results]
    assert all(path and path.is_file() for path in paths)
    assert paths[0].stem == paths[1].stem
    assert paths[0].parts[-5:-1] == (
        "RECEBIDAS",
        "2026-07-01_a_2026-07-13",
        "ATIVAS",
        "XML",
    )
    assert xml.exists() and pdf.exists()  # technical cache is immutable
    assert not list(options.root.rglob("*.part"))


def test_repeat_is_idempotent_and_collision_never_overwrites(tmp_path: Path) -> None:
    xml, pdf, service, options = build_export_case(tmp_path)
    first = service.export((document(xml, pdf),), formats=("xml",), options=options)
    second = service.export((document(xml, pdf),), formats=("xml",), options=options)

    assert first.saved == 1
    assert second.existing == 1


def test_cancelled_goes_to_cancelled_folder_and_missing_pdf_is_unavailable(tmp_path: Path) -> None:
    xml, _, service, options = build_export_case(tmp_path)

    result = service.export(
        (document(xml, None, cancelled=True),),
        formats=("xml", "pdf"),
        options=options,
    )

    assert result.results[0].status == FileStatus.DOWNLOADED
    assert "CANCELADAS" in result.results[0].path.parts
    assert result.results[1].status == FileStatus.UNAVAILABLE


def test_invalid_cache_is_not_exported(tmp_path: Path) -> None:
    xml, _, service, options = build_export_case(tmp_path)
    xml.write_bytes(b"<html>login</html>")

    result = service.export((document(xml, None),), formats=("xml",), options=options)

    assert result.failed == 1
    assert not list(options.root.rglob("*.xml"))

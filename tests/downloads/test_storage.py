from datetime import date
from io import BytesIO
from pathlib import Path

from pypdf import PdfWriter

from app.domain.enums import FileStatus, NoteDirection
from app.domain.note import PortalNote
from app.domain.operation import DestinationOptions
from app.downloads.storage import (
    cleanup_operation_temp,
    prepare_operation_temp,
    sha256_file,
    store_validated_download,
)


XML_ONE = b"<NFSe><infNFSe><nNFSe>123</nNFSe></infNFSe></NFSe>"
XML_TWO = b"<NFSe><infNFSe><nNFSe>456</nNFSe></infNFSe></NFSe>"


def make_pdf() -> bytes:
    buffer = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(buffer)
    return buffer.getvalue()


def note() -> PortalNote:
    return PortalNote(
        portal_id="fixture-1",
        row_signature="row-fixture-1",
        note_number="12345",
        issue_date=date(2026, 7, 13),
        issuer_cnpj="00902087300013",
    )


def store(source: Path, destination: Path, extension: str = "xml"):
    return store_validated_download(
        source,
        note=note(),
        extension=extension,
        options=DestinationOptions(destination),
        direction=NoteDirection.RECEIVED,
        date_from=date(2026, 7, 1),
        date_to=date(2026, 7, 13),
    )


def test_valid_download_is_published_atomically_in_expected_structure(tmp_path: Path) -> None:
    source = tmp_path / "temp" / "download.xml"
    source.parent.mkdir()
    source.write_bytes(XML_ONE)

    result = store(source, tmp_path / "destination")

    assert result.status == FileStatus.DOWNLOADED
    assert result.path is not None and result.path.is_file()
    assert result.path.parts[-4:-1] == (
        "RECEBIDAS",
        "2026-07-01_a_2026-07-13",
        "XML",
    )
    assert result.sha256 == sha256_file(result.path)
    assert source.exists() is False
    assert not list(result.path.parent.glob("*.part"))


def test_valid_existing_file_with_same_hash_is_not_downloaded_again(tmp_path: Path) -> None:
    destination = tmp_path / "destination"
    first_source = tmp_path / "first.xml"
    first_source.write_bytes(XML_ONE)
    first = store(first_source, destination)
    second_source = tmp_path / "second.xml"
    second_source.write_bytes(XML_ONE)

    second = store(second_source, destination)

    assert second.status == FileStatus.ALREADY_EXISTS
    assert second.path == first.path
    assert second_source.exists() is False


def test_invalid_download_goes_to_quarantine_and_never_final_folder(tmp_path: Path) -> None:
    source = tmp_path / "download.xml"
    source.write_bytes(b"<html>login</html>")

    result = store(source, tmp_path / "destination")

    assert result.status == FileStatus.INVALID
    assert result.path is None
    assert result.quarantine_path is not None and result.quarantine_path.is_file()
    assert not list((tmp_path / "destination").rglob("*.part"))


def test_invalid_existing_file_is_quarantined_before_replacement(tmp_path: Path) -> None:
    destination = tmp_path / "destination"
    source = tmp_path / "first.xml"
    source.write_bytes(XML_ONE)
    first = store(source, destination)
    assert first.path is not None
    first.path.write_bytes(b"broken")
    replacement = tmp_path / "replacement.xml"
    replacement.write_bytes(XML_ONE)

    result = store(replacement, destination)

    assert result.status == FileStatus.DOWNLOADED
    assert result.path == first.path
    assert result.path.read_bytes() == XML_ONE
    assert list((destination / ".quarantine").glob("*.xml"))


def test_different_valid_file_is_not_overwritten_on_name_collision(tmp_path: Path) -> None:
    destination = tmp_path / "destination"
    first_source = tmp_path / "first.xml"
    first_source.write_bytes(XML_ONE)
    first = store(first_source, destination)
    second_source = tmp_path / "second.xml"
    second_source.write_bytes(XML_TWO)

    second = store(second_source, destination)

    assert first.path is not None and second.path is not None
    assert second.status == FileStatus.DOWNLOADED
    assert second.path != first.path
    assert second.sha256[:8] in second.path.stem
    assert first.path.read_bytes() == XML_ONE
    assert second.path.read_bytes() == XML_TWO


def test_pdf_uses_same_base_name_and_is_validated_independently(tmp_path: Path) -> None:
    xml_source = tmp_path / "download.xml"
    xml_source.write_bytes(XML_ONE)
    xml = store(xml_source, tmp_path / "destination")
    pdf_source = tmp_path / "download.pdf"
    pdf_source.write_bytes(make_pdf())
    pdf = store(pdf_source, tmp_path / "destination", "pdf")

    assert xml.path is not None and pdf.path is not None
    assert xml.path.stem == pdf.path.stem
    assert pdf.status == FileStatus.DOWNLOADED


def test_operation_temp_is_unique_and_cleanup_removes_incomplete_files(tmp_path: Path) -> None:
    operation = prepare_operation_temp(tmp_path / "downloads_temp", "operation-1")
    (operation / "incomplete.tmp").write_bytes(b"partial")

    cleanup_operation_temp(operation)

    assert operation.exists() is False

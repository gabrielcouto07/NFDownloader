from io import BytesIO

from pypdf import PdfWriter

from app.downloads.validator import validate_pdf_bytes, validate_xml_bytes


def make_pdf() -> bytes:
    buffer = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(buffer)
    return buffer.getvalue()


def test_valid_fiscal_xml_is_accepted() -> None:
    payload = b"<NFSe><infNFSe><nNFSe>123</nNFSe></infNFSe></NFSe>"

    assert validate_xml_bytes(payload).valid is True


def test_html_and_malformed_xml_are_rejected() -> None:
    assert validate_xml_bytes(b"<html><body>login</body></html>").valid is False
    assert validate_xml_bytes(b"<NFSe><broken>").valid is False


def test_valid_pdf_is_accepted() -> None:
    assert validate_pdf_bytes(make_pdf()).valid is True


def test_html_and_broken_pdf_are_rejected() -> None:
    assert validate_pdf_bytes(b"<html>erro</html>").valid is False
    assert validate_pdf_bytes(b"%PDF-1.4\n%%EOF").valid is False

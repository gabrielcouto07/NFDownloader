"""Tests for local NFS-e PDF generation and validation."""

from __future__ import annotations

from datetime import datetime
from io import BytesIO as _StdBytesIO

import pytest

from app.clients.nfse_client import NfseRemoteDocument
from app.services.nfse_parser import NfseXmlParser, ParsedNfseXml
from app.services.pdf_service import PdfService, build_fallback_pdf, validate_generated_pdf_bytes, validate_pdf_bytes


def test_pdf_fallback_with_valid_xml_has_visible_text():
    parsed = ParsedNfseXml(
        numero_nfse="123",
        codigo_verificacao="ABC123",
        data_emissao=datetime(2026, 6, 10, 9, 0),
        competencia="2026-06",
        cnpj_prestador="11111111000111",
        nome_prestador="Fornecedor Teste",
        cnpj_tomador="22222222000122",
        nome_tomador="Empresa Tomadora",
        valor_servico="1500.00",
        municipio="Belo Horizonte",
        xml_path=r"J:\TI\teste\FiscalDownloader\NFSE\RECEBIDAS\XML\2026\06\nfse.xml",
    )

    payload = build_fallback_pdf(data=parsed, nsu="153")
    validation = validate_pdf_bytes(payload)

    assert validation.valid is True
    assert "NFS-e" in validation.extracted_text
    assert "Prestador" in validation.extracted_text
    assert "Tomador" in validation.extracted_text


def test_pdf_fallback_with_incomplete_xml_uses_nao_informado():
    payload = build_fallback_pdf(data=ParsedNfseXml(), nsu=None)
    validation = validate_pdf_bytes(payload)

    assert validation.valid is True
    assert "Nao informado" in validation.extracted_text
    assert "Prestador" in validation.extracted_text
    assert "Tomador" in validation.extracted_text


def test_pdf_fallback_exposes_visual_consulta_marker():
    payload = build_fallback_pdf(
        data=ParsedNfseXml(
            numero_nfse="321",
            codigo_verificacao="CHAVE321",
            nome_prestador="Fornecedor Visual",
            nome_tomador="Tomador Visual",
        ),
        nsu="321",
    )
    validation = validate_pdf_bytes(payload)

    assert validation.valid is True
    assert "Consulta publica" in validation.extracted_text
    assert "Documento Auxiliar da NFS-e" in validation.extracted_text


def test_pdf_fallback_uses_bytesio_buffer(monkeypatch):
    created = {"used": False}

    class TrackingBytesIO(_StdBytesIO):
        def __init__(self, *args, **kwargs):
            created["used"] = True
            super().__init__(*args, **kwargs)

    monkeypatch.setattr("app.services.pdf_service.BytesIO", TrackingBytesIO)

    payload = build_fallback_pdf(data=ParsedNfseXml(numero_nfse="999", nome_prestador="Fornecedor", nome_tomador="Tomador"))

    assert created["used"] is True
    assert payload.startswith(b"%PDF")


def test_pdf_build_exception_does_not_create_disk_file(monkeypatch, tmp_path):
    monkeypatch.setattr("app.services.pdf_service.canvas.Canvas.save", lambda self: (_ for _ in ()).throw(RuntimeError("boom")))

    with pytest.raises(RuntimeError, match="boom"):
        build_fallback_pdf(data=ParsedNfseXml(numero_nfse="123", nome_prestador="Fornecedor", nome_tomador="Tomador"))

    assert list(tmp_path.iterdir()) == []


def test_generated_pdf_smaller_than_500_bytes_is_rejected():
    with pytest.raises(ValueError, match="muito pequeno"):
        validate_generated_pdf_bytes(b"%PDF-1.4\n%%EOF")


async def test_invalid_official_pdf_is_rejected_and_unavailable_is_returned(monkeypatch):
    document = NfseRemoteDocument(
        document_id="doc-1",
        number="123",
        series=None,
        issue_date=datetime(2026, 6, 10, 9, 0),
        query_type="recebidas",
        issuer_name="Fornecedor Teste",
        issuer_cnpj="11111111000111",
        recipient_name="Empresa Tomadora",
        recipient_cnpj="22222222000122",
        access_key="ABC123",
        xml_content="<NFSe><nNFSe>123</nNFSe></NFSe>",
        pdf_content=b"<html>erro</html>",
        nsu=153,
    )

    class DummyClient:
        async def download_pdf_by_access_key(self, access_key):
            return b""

        async def download_xml_by_access_key(self, access_key):
            return document.xml_content

    monkeypatch.setattr(
        "app.services.pdf_service.PdfService.build_fallback_pdf_for_document",
        lambda self, document, xml_content=None: b"not-a-pdf",
    )

    resolution = await PdfService().resolve_pdf(DummyClient(), document)

    assert resolution.content is None
    assert resolution.used_fallback is False
    assert resolution.source == "none"


async def test_pdf_fallback_failure_returns_unavailable(monkeypatch):
    document = NfseRemoteDocument(
        document_id="doc-2",
        number="124",
        series=None,
        issue_date=datetime(2026, 6, 10, 9, 0),
        query_type="recebidas",
        issuer_name="Fornecedor Teste",
        issuer_cnpj="11111111000111",
        recipient_name="Empresa Tomadora",
        recipient_cnpj="22222222000122",
        access_key="ABC124",
        xml_content="<NFSe><nNFSe>124</nNFSe></NFSe>",
        pdf_content=None,
        nsu=154,
    )

    class DummyClient:
        async def download_pdf_by_access_key(self, access_key):
            return None

        async def download_xml_by_access_key(self, access_key):
            return document.xml_content

    monkeypatch.setattr(
        "app.services.pdf_service.PdfService.build_fallback_pdf_for_document",
        lambda self, document, xml_content=None: (_ for _ in ()).throw(RuntimeError("boom")),
    )

    resolution = await PdfService().resolve_pdf(DummyClient(), document)

    assert resolution.content is None
    assert resolution.used_fallback is False
    assert resolution.source == "none"


def test_nfse_parser_does_not_copy_first_cnpj_to_all_roles():
    xml = """
    <NFSe>
      <infNFSe>
        <nNFSe>456</nNFSe>
        <prest><CNPJ>11111111000111</CNPJ><xNome>Prestador</xNome></prest>
        <toma><CNPJ>22222222000122</CNPJ><xNome>Tomador</xNome></toma>
      </infNFSe>
    </NFSe>
    """

    parsed = NfseXmlParser().parse(xml)

    assert parsed.cnpj_prestador == "11111111000111"
    assert parsed.cnpj_tomador == "22222222000122"
    assert parsed.cnpj_intermediario is None

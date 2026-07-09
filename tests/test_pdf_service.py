"""Tests for local NFS-e PDF generation and validation."""

from __future__ import annotations

from datetime import datetime
from io import BytesIO as _StdBytesIO

import pytest

from app.clients.nfse_client import NfseRemoteDocument
from app.config import settings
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


async def test_pdf_service_does_not_generate_local_pdf_when_fallback_is_disabled(monkeypatch):
    original_flag = settings.nfse_enable_pdf_fallback
    settings.nfse_enable_pdf_fallback = False
    document = NfseRemoteDocument(
        document_id="doc-no-local-pdf",
        number="126",
        series=None,
        issue_date=datetime(2026, 7, 8, 9, 0),
        query_type="recebidas",
        issuer_name="Fornecedor Teste",
        issuer_cnpj="11111111000111",
        recipient_name="Empresa Tomadora",
        recipient_cnpj="22222222000122",
        access_key="ABC126",
        xml_content="<NFSe><nNFSe>126</nNFSe></NFSe>",
        pdf_content=None,
        nsu=156,
    )
    calls = {"fallback": 0}

    class DummyClient:
        async def download_pdf_by_access_key(self, access_key):
            return None

        async def download_public_portal_pdf_by_access_key(self, access_key):
            return None

        async def download_xml_by_access_key(self, access_key):
            return document.xml_content

    def forbidden_fallback(self, document, xml_content=None):
        calls["fallback"] += 1
        return b"%PDF-1.4\n%%EOF"

    monkeypatch.setattr("app.services.pdf_service.PdfService.build_fallback_pdf_for_document", forbidden_fallback)

    try:
        resolution = await PdfService().resolve_pdf(DummyClient(), document)
    finally:
        settings.nfse_enable_pdf_fallback = original_flag

    assert resolution.content is None
    assert resolution.source == "none"
    assert calls["fallback"] == 0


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


def test_nfse_parser_supports_nt009_string_cnpj_and_adjustment_groups():
    xml = """
    <NFSe>
      <infNFSe>
        <nNFSe>9001</nNFSe>
        <dhEmi>2026-07-08T09:00:00</dhEmi>
        <prest><CNPJ>00AB110001ZZ</CNPJ><xNome>Prestador NT009</xNome></prest>
        <toma><CNPJ>00CD220001YY</CNPJ><xNome>Tomador NT009</xNome></toma>
        <interm><CNPJ>00EF330001XX</CNPJ><xNome>Intermediario NT009</xNome></interm>
        <gIBSCBSAjuste>
          <finNFSe>1</finNFSe>
          <tpNFSeDebito>2</tpNFSeDebito>
          <tpNFSeCredito>3</tpNFSeCredito>
          <vAjusteBC>15.50</vAjusteBC>
          <vCalcAjusteBCISSQN>5.10</vCalcAjusteBCISSQN>
          <vCalcAjusteBCIBSCBS>7.90</vCalcAjusteBCIBSCBS>
        </gIBSCBSAjuste>
      </infNFSe>
    </NFSe>
    """

    parsed = NfseXmlParser().parse(xml)

    assert parsed.cnpj_prestador == "00AB110001ZZ"
    assert parsed.cnpj_tomador == "00CD220001YY"
    assert parsed.cnpj_intermediario == "00EF330001XX"
    assert parsed.fin_nfse == "1"
    assert parsed.tp_nfse_debito == "2"
    assert parsed.tp_nfse_credito == "3"
    assert parsed.valor_ajuste_bc == "15.50"
    assert parsed.valor_calc_ajuste_bc_issqn == "5.10"
    assert parsed.valor_calc_ajuste_bc_ibscbs == "7.90"
    assert parsed.layout_version == "NT009"


def test_nfse_parser_keeps_legacy_adjustment_fields_with_deprecation_log(monkeypatch):
    xml = """
    <NFSe>
      <infNFSe>
        <nNFSe>9002</nNFSe>
        <prest><CNPJ>00112233000144</CNPJ><xNome>Prestador Antigo</xNome></prest>
        <toma><CNPJ>00556677000188</CNPJ><xNome>Tomador Antigo</xNome></toma>
        <vDedRed>22.00</vDedRed>
        <gReeRepRes><vReeRepRes>11.00</vReeRepRes><vCalcReeRepRes>2.75</vCalcReeRepRes></gReeRepRes>
        <vCalcDR>3.50</vCalcDR>
      </infNFSe>
    </NFSe>
    """

    warning_messages: list[str] = []

    def capture_warning(message, *args, **kwargs):
        if args:
            message = message % args
        warning_messages.append(str(message))

    monkeypatch.setattr("app.services.nfse_parser.logger.warning", capture_warning)
    parsed = NfseXmlParser().parse(xml)

    assert parsed.valor_ajuste_bc == "22.00"
    assert parsed.valor_calc_ajuste_bc_issqn == "3.50"
    assert parsed.valor_calc_ajuste_bc_ibscbs == "2.75"
    assert parsed.layout_version == "LEGACY_COMPAT"
    assert any("Layout legado NFSe detectado no XML" in message for message in warning_messages)


async def test_pdf_service_skips_legacy_danfse_api_when_deprecated(monkeypatch):
    original_flag = settings.nfse_danfse_api_deprecated
    original_fallback = settings.nfse_enable_pdf_fallback
    settings.nfse_danfse_api_deprecated = True
    settings.nfse_enable_pdf_fallback = True
    document = NfseRemoteDocument(
        document_id="doc-nt009-local",
        number="125",
        series=None,
        issue_date=datetime(2026, 7, 8, 9, 0),
        query_type="recebidas",
        issuer_name="Fornecedor Teste",
        issuer_cnpj="00AB110001ZZ",
        recipient_name="Empresa Tomadora",
        recipient_cnpj="00CD220001YY",
        access_key="ABC125",
        xml_content="<NFSe><nNFSe>125</nNFSe><prest><CNPJ>00AB110001ZZ</CNPJ></prest><toma><CNPJ>00CD220001YY</CNPJ></toma></NFSe>",
        pdf_content=None,
        nsu=155,
    )
    calls = {"official_pdf": 0, "public_pdf": 0}

    class DummyClient:
        async def download_pdf_by_access_key(self, access_key):
            calls["official_pdf"] += 1
            return None

        async def download_public_portal_pdf_by_access_key(self, access_key):
            calls["public_pdf"] += 1
            return None

        async def download_xml_by_access_key(self, access_key):
            return document.xml_content

    try:
        resolution = await PdfService().resolve_pdf(DummyClient(), document)
    finally:
        settings.nfse_danfse_api_deprecated = original_flag
        settings.nfse_enable_pdf_fallback = original_fallback

    assert resolution.content is not None
    assert resolution.used_fallback is False
    assert resolution.source == "local_generation"
    assert resolution.strategy_label == "C_GERACAO_LOCAL"
    assert calls["official_pdf"] == 0
    assert calls["public_pdf"] == 0

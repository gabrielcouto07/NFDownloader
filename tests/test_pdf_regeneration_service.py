"""Tests for local regeneration of PDFs from existing NFS-e XML files."""

from __future__ import annotations

from pathlib import Path

from app.database import SessionLocal
from app.main import app
from app.models import Document
from app.services.pdf_regeneration_service import PdfRegenerationService
from app.services.pdf_service import build_fallback_pdf, validate_pdf_file
from app.services.nfse_parser import ParsedNfseXml
from app.utils import db_now
from fastapi.testclient import TestClient


def _write_xml(path: Path, number: str = "123") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"""
        <NFSe>
          <infNFSe Id="NFSE{number}">
            <nNFSe>{number}</nNFSe>
            <dhEmi>2026-06-10T09:00:00</dhEmi>
            <dCompet>2026-06</dCompet>
            <prest><CNPJ>11111111000111</CNPJ><xNome>Fornecedor</xNome></prest>
            <toma><CNPJ>22222222000122</CNPJ><xNome>Tomador</xNome></toma>
            <vServ>100.00</vServ>
            <xMun>Belo Horizonte</xMun>
          </infNFSe>
        </NFSe>
        """,
        encoding="utf-8",
    )


def test_regeneration_generates_missing_pdf_from_existing_xml(isolated_runtime):
    root = isolated_runtime / "storage" / "NFSE"
    xml_path = root / "RECEBIDAS" / "XML" / "2026" / "06" / "nfse_123.xml"
    pdf_path = root / "RECEBIDAS" / "PDF" / "2026" / "06" / "nfse_123.pdf"
    _write_xml(xml_path)

    db = SessionLocal()
    try:
        summary = PdfRegenerationService(db).regenerate_pdfs_from_existing_xmls(query_type="recebidas")
    finally:
        db.close()

    validation = validate_pdf_file(pdf_path)
    assert summary.xmls_found == 1
    assert summary.pdfs_missing_generated == 1
    assert validation.valid is True
    assert "Prestador" in validation.extracted_text
    assert "Tomador" in validation.extracted_text


def test_regeneration_quarantines_blank_pdf_and_replaces_it(isolated_runtime):
    root = isolated_runtime / "storage" / "NFSE"
    xml_path = root / "RECEBIDAS" / "XML" / "2026" / "06" / "nfse_124.xml"
    pdf_path = root / "RECEBIDAS" / "PDF" / "2026" / "06" / "nfse_124.pdf"
    _write_xml(xml_path, number="124")
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    pdf_path.write_bytes(b"%PDF-1.4\n%%EOF")

    db = SessionLocal()
    try:
        summary = PdfRegenerationService(db).regenerate_pdfs_from_existing_xmls(query_type="recebidas")
    finally:
        db.close()

    assert summary.pdfs_invalid_replaced == 1
    assert summary.pdfs_quarantined == 1
    assert validate_pdf_file(pdf_path).valid is True
    assert list((root.parent / "CONFIG" / "NFSE_RUNTIME" / "quarantine" / "pdf_blank").rglob("nfse_124.pdf"))


def test_regeneration_keeps_existing_valid_pdf_when_force_false(isolated_runtime):
    root = isolated_runtime / "storage" / "NFSE"
    xml_path = root / "RECEBIDAS" / "XML" / "2026" / "06" / "nfse_125.xml"
    pdf_path = root / "RECEBIDAS" / "PDF" / "2026" / "06" / "nfse_125.pdf"
    _write_xml(xml_path, number="125")
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    pdf_payload = build_fallback_pdf(
        data=ParsedNfseXml(
            numero_nfse="125",
            cnpj_prestador="11111111000111",
            nome_prestador="Fornecedor",
            cnpj_tomador="22222222000122",
            nome_tomador="Tomador",
            xml_path=str(xml_path),
        )
    )
    pdf_path.write_bytes(pdf_payload)
    original_payload = pdf_path.read_bytes()

    db = SessionLocal()
    try:
        summary = PdfRegenerationService(db).regenerate_pdfs_from_existing_xmls(query_type="recebidas")
    finally:
        db.close()

    assert summary.pdfs_valid_kept == 1
    assert pdf_path.read_bytes() == original_payload


def test_regeneration_does_not_touch_nsu_state_or_call_api(isolated_runtime):
    root = isolated_runtime / "storage" / "NFSE"
    state_path = root.parent / "CONFIG" / "NFSE_RUNTIME" / "state" / "last_nsu_12345678000195_recebidas_homologacao.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_payload = '{"last_nsu": 152, "next_nsu": 153}'
    state_path.write_text(state_payload, encoding="utf-8")
    xml_path = root / "EMITIDAS" / "XML" / "2026" / "06" / "nfse_126.xml"
    _write_xml(xml_path, number="126")

    db = SessionLocal()
    try:
        summary = PdfRegenerationService(db).regenerate_pdfs_from_existing_xmls(query_type="ambos")
        indexed_count = db.query(Document).filter(Document.file_format == "PDF").count()
    finally:
        db.close()

    assert summary.pdfs_missing_generated == 1
    assert indexed_count == 1
    assert state_path.read_text(encoding="utf-8") == state_payload


def test_regeneration_endpoint_and_ui_button_use_saved_xmls(isolated_runtime):
    root = isolated_runtime / "storage" / "NFSE"
    xml_path = root / "RECEBIDAS" / "XML" / "2026" / "06" / "nfse_127.xml"
    _write_xml(xml_path, number="127")

    with TestClient(app) as client:
        page = client.get("/documents/view")
        response = client.post(
            "/documents/regenerate-pdfs",
            json={"tipo": "recebidas", "data_inicial": "01/06/2026", "data_final": "30/06/2026"},
        )

    payload = response.json()
    assert page.status_code == 200
    assert "Regenerar PDFs dos XMLs existentes" in page.text
    assert response.status_code == 200
    assert payload["success"] is True
    assert payload["pdfs_missing_generated"] == 1

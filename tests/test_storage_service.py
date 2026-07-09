"""Focused tests for the final NFS-e storage rules."""

from __future__ import annotations

from datetime import datetime
import pytest

from app.clients.nfse_client import NfseRemoteDocument
from app.services.storage_service import StorageService
from app.utils import build_file_name, file_already_exists_on_disk


def _document() -> NfseRemoteDocument:
    return NfseRemoteDocument(
        document_id="doc-1",
        number="789",
        series=None,
        issue_date=datetime(2026, 6, 15, 9, 0),
        query_type="recebidas",
        issuer_name="Fornecedor Teste",
        issuer_cnpj="11111111000111",
        recipient_name="Empresa Tomadora",
        recipient_cnpj="22222222000122",
        access_key="12345678901234567890123456789012345678901234",
        nsu=789,
    )


def test_storage_service_uses_final_filename_pattern(isolated_runtime):
    storage = StorageService()

    outcome = storage.save_xml(_document(), "<NFSe />")

    assert outcome.path.name == "NFSE-XML-2026-06-15-789-EMPRESA_TOMADORA.xml"
    assert "RECEBIDAS" in str(outcome.path)
    assert "XML" in str(outcome.path)
    assert "\\2026\\" not in str(outcome.path)


def test_storage_service_skips_existing_file_by_number_token(isolated_runtime):
    storage = StorageService()
    first = storage.save_xml(_document(), "<NFSe>1</NFSe>")
    second = storage.save_xml(_document(), "<NFSe>2</NFSe>")

    assert first.saved is True
    assert second.already_exists is True
    assert second.path == first.path


def test_build_file_name_sanitizes_tomador_and_long_number():
    filename = build_file_name(
        "pdf",
        "2026-07-09",
        "1234567890123456789012345678901234567890",
        "Clínica São Gabriel Ltda. & Filhos",
    )

    assert filename == "NFSE-PDF-2026-07-09-123456789012345-CLINICA_SAO_GABRIEL_LTDA_FILHO.pdf"


def test_file_already_exists_on_disk_scans_filename(tmp_path):
    (tmp_path / "NFSE-XML-2026-07-09-789-EMPRESA.xml").write_text("<xml />", encoding="utf-8")

    assert file_already_exists_on_disk(tmp_path, "2026-07-09-789") is True
    assert file_already_exists_on_disk(tmp_path, "999") is False


def test_storage_manager_rejects_pdf_string_content(tmp_path):
    storage = StorageService(str(tmp_path))

    with pytest.raises(ValueError, match="PDF content must be bytes, not str"):
        storage.save_pdf(
            content="<xml>nao-e-pdf</xml>",
            nsu="789",
            access_key="123",
            document_family="NFSE",
            status="recebidas",
            reference_date=datetime(2026, 6, 15),
        )


def test_storage_manager_rejects_pdf_without_header(tmp_path):
    storage = StorageService(str(tmp_path))

    with pytest.raises(ValueError, match="PDF content does not start with valid %PDF header"):
        storage.save_pdf(
            content=b"not really a pdf",
            nsu="789",
            access_key="123",
            document_family="NFSE",
            status="recebidas",
            reference_date=datetime(2026, 6, 15),
        )

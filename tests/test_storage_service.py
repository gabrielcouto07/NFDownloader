"""Focused tests for the final NFS-e storage rules."""

from __future__ import annotations

from datetime import datetime
import pytest

from app.clients.nfse_client import NfseRemoteDocument
from app.config import settings
from app.services.storage_service import StorageService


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

    assert outcome.path.name == "XML_NFSE_789_2026-06-15_11111111000111_78901234.xml"
    assert "RECEBIDAS" in str(outcome.path)
    assert "XML" in str(outcome.path)
    assert "\\2026\\" not in str(outcome.path)


def test_storage_service_suffix_policy_creates_numbered_collision_file(isolated_runtime):
    original_policy = settings.nfse_collision_policy
    settings.nfse_collision_policy = "suffix"
    try:
        storage = StorageService()
        first = storage.save_xml(_document(), "<NFSe>1</NFSe>")
        second = storage.save_xml(_document(), "<NFSe>2</NFSe>")
    finally:
        settings.nfse_collision_policy = original_policy

    assert first.saved is True
    assert second.saved is True
    assert second.path.name == "XML_NFSE_789_2026-06-15_11111111000111_78901234_2.xml"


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

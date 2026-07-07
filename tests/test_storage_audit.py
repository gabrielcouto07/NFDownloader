from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.routers import storage as storage_router
from app.services.storage_service import StorageService


def test_audit_structure_reports_unexpected_and_misplaced(tmp_path):
    storage = StorageService(str(tmp_path))

    legacy_xml_dir = Path(tmp_path) / "NFSE" / "RECEBIDAS" / "2026" / "06"
    legacy_pdf_dir = Path(tmp_path) / "NFSE" / "EMITIDAS" / "2026" / "07"
    legacy_xml_dir.mkdir(parents=True, exist_ok=True)
    legacy_pdf_dir.mkdir(parents=True, exist_ok=True)
    (legacy_xml_dir / "old.xml").write_text("<xml />", encoding="utf-8")
    (legacy_pdf_dir / "old.pdf").write_bytes(b"%PDF-1.4\n%%EOF")

    audit = storage.audit_structure()

    assert len(audit["expected_folders"]) == 4
    assert all(item["exists"] is True for item in audit["expected_folders"])
    assert str(legacy_xml_dir) in audit["unexpected_folders"]
    assert str(legacy_pdf_dir) in audit["unexpected_folders"]
    assert str(legacy_xml_dir / "old.xml") in audit["misplaced_files"]
    assert str(legacy_pdf_dir / "old.pdf") in audit["misplaced_files"]


def test_rebuild_clean_structure_moves_files_and_removes_empty_folders(tmp_path):
    storage = StorageService(str(tmp_path))

    legacy_xml_dir = Path(tmp_path) / "NFSE" / "RECEBIDAS" / "2026" / "06"
    legacy_pdf_dir = Path(tmp_path) / "NFSE" / "EMITIDAS" / "2026" / "07"
    legacy_xml_dir.mkdir(parents=True, exist_ok=True)
    legacy_pdf_dir.mkdir(parents=True, exist_ok=True)
    xml_file = legacy_xml_dir / "old.xml"
    pdf_file = legacy_pdf_dir / "old.pdf"
    xml_file.write_text("<xml />", encoding="utf-8")
    pdf_file.write_bytes(b"%PDF-1.4\n%%EOF")

    summary = storage.rebuild_clean_structure()

    assert summary["moved"] == 2
    assert summary["removed_folders"] >= 2
    assert summary["errors"] == []
    assert (Path(tmp_path) / "NFSE" / "RECEBIDAS" / "XML" / "old.xml").exists()
    assert (Path(tmp_path) / "NFSE" / "EMITIDAS" / "PDF" / "old.pdf").exists()
    assert not legacy_xml_dir.exists()
    assert not legacy_pdf_dir.exists()


def test_storage_audit_and_rebuild_endpoints(monkeypatch, tmp_path):
    storage = StorageService(str(tmp_path))
    legacy_dir = Path(tmp_path) / "NFSE" / "RECEBIDAS" / "2026" / "06"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    (legacy_dir / "old.xml").write_text("<xml />", encoding="utf-8")

    monkeypatch.setattr(storage_router, "storage_manager", storage)

    with TestClient(app) as client:
        audit_response = client.get("/api/storage/audit")
        assert audit_response.status_code == 200
        audit_payload = audit_response.json()
        assert str(legacy_dir) in audit_payload["unexpected_folders"]
        assert str(legacy_dir / "old.xml") in audit_payload["misplaced_files"]

        rebuild_response = client.post("/api/storage/rebuild")
        assert rebuild_response.status_code == 200
        rebuild_payload = rebuild_response.json()
        assert rebuild_payload["moved"] == 1
        assert rebuild_payload["errors"] == []
        assert (Path(tmp_path) / "NFSE" / "RECEBIDAS" / "XML" / "old.xml").exists()

"""Integration tests for the NFS-e focused downloader flow."""

import asyncio
import base64
from datetime import datetime, timedelta
import gzip
import json
from pathlib import Path
import shutil
import tempfile
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.clients.nfse_client import (
    NfseBatchProgress,
    NfseBatchScan,
    NfseClient,
    NfseClientError,
    NfseFetchResult,
    NfseRateLimitError,
    NfseRemoteDocument,
    NfseSslError,
)
from app.config import settings
from app.database import SessionLocal
from app.main import app
from app.models import AppState, Document, NfseCursorState, SyncLog
from app.schemas import SyncRequest, SyncResponse
from app.services.lock_service import LockService
from app.services.nfse_service import NFSE_SYNC_GUARD, PersistStats
from app.services.state_service import StateService
from app.services.storage_service import StorageService, storage_manager
from app.services.sync_worker import NfseSyncWorker
from app.utils import db_now


@pytest.fixture(autouse=True)
def reset_runtime_state():
    original_use_mock = settings.use_mock_sefaz
    original_api_base = settings.nfse_api_base_url
    original_max_batches = settings.nfse_real_max_batches
    original_max_docs = settings.nfse_real_max_docs_per_run
    original_empty_batches = settings.nfse_max_empty_filter_batches
    original_stop_after_first = settings.nfse_stop_after_first_match
    original_save_all = settings.nfse_save_all_received_dfes
    original_pdf_fallback = settings.nfse_enable_pdf_fallback
    original_sync_interval = settings.nfse_sync_interval_seconds
    original_background_sync_enabled = settings.nfse_background_sync_enabled
    original_real_start_nsu = settings.nfse_real_start_nsu
    original_base_nsu = settings.nfse_base_nsu
    original_danfse_deprecated = settings.nfse_danfse_api_deprecated
    original_historical_recovery_enabled = settings.nfse_historical_recovery_enabled
    original_historical_recovery_max_batches = settings.nfse_historical_recovery_max_batches
    original_historical_recovery_start_nsu = settings.nfse_historical_recovery_start_nsu
    settings.use_mock_sefaz = True
    settings.nfse_api_base_url = ""
    settings.nfse_real_start_nsu = ""
    settings.nfse_base_nsu = "350000000000000"
    settings.nfse_danfse_api_deprecated = False

    session = SessionLocal()
    session.query(Document).delete()
    session.query(SyncLog).delete()
    session.query(AppState).delete()
    session.query(NfseCursorState).delete()
    session.commit()
    session.close()

    for child in storage_manager.base_dir.iterdir():
        if child.is_file():
            child.unlink()
        else:
            shutil.rmtree(child, ignore_errors=True)
    storage_manager.ensure_base_structure()

    yield

    settings.use_mock_sefaz = original_use_mock
    settings.nfse_api_base_url = original_api_base
    settings.nfse_real_max_batches = original_max_batches
    settings.nfse_real_max_docs_per_run = original_max_docs
    settings.nfse_max_empty_filter_batches = original_empty_batches
    settings.nfse_stop_after_first_match = original_stop_after_first
    settings.nfse_save_all_received_dfes = original_save_all
    settings.nfse_enable_pdf_fallback = original_pdf_fallback
    settings.nfse_sync_interval_seconds = original_sync_interval
    settings.nfse_background_sync_enabled = original_background_sync_enabled
    settings.nfse_real_start_nsu = original_real_start_nsu
    settings.nfse_base_nsu = original_base_nsu
    settings.nfse_danfse_api_deprecated = original_danfse_deprecated
    settings.nfse_historical_recovery_enabled = original_historical_recovery_enabled
    settings.nfse_historical_recovery_max_batches = original_historical_recovery_max_batches
    settings.nfse_historical_recovery_start_nsu = original_historical_recovery_start_nsu


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def _recent_period(days: int = 7) -> tuple[str, str]:
    end_date = db_now().date()
    start_date = end_date - timedelta(days=days - 1)
    return start_date.strftime("%d/%m/%Y"), end_date.strftime("%d/%m/%Y")


def test_storage_resolves_new_nfe_xml_tree():
    with tempfile.TemporaryDirectory() as tempdir:
        storage = StorageService(tempdir)
        target = storage.resolve_document_directory(
            document_family="NFE",
            file_format="XML",
            status="autorizada",
            reference_date=datetime(2026, 6, 15),
        )

        assert target == Path(tempdir) / "NFE" / "XML" / "autorizadas" / "2026" / "06"


def test_storage_resolves_new_nfse_pdf_tree():
    with tempfile.TemporaryDirectory() as tempdir:
        storage = StorageService(tempdir)
        target = storage.resolve_document_directory(
            document_family="NFSE",
            file_format="PDF",
            status="emitida",
            reference_date=datetime(2026, 6, 15),
        )

        assert target == Path(tempdir) / "NFSE" / "EMITIDAS" / "PDF"


def test_rebuild_nfse_structure_removes_legacy_dirs():
    with tempfile.TemporaryDirectory() as tempdir:
        storage = StorageService(tempdir)
        legacy_dir = Path(tempdir) / "NFSE" / "CANCELADAS"
        legacy_dir.mkdir(parents=True, exist_ok=True)
        (legacy_dir / "arquivo.txt").write_text("legacy", encoding="utf-8")

        rebuilt_root = storage.rebuild_nfse_structure()

        assert rebuilt_root == (Path(tempdir) / "NFSE").resolve()
        assert not legacy_dir.exists()
        assert (rebuilt_root / "RECEBIDAS" / "XML").exists()
        assert (rebuilt_root / "RECEBIDAS" / "PDF").exists()
        assert (rebuilt_root / "EMITIDAS" / "XML").exists()
        assert (rebuilt_root / "EMITIDAS" / "PDF").exists()
        assert not (rebuilt_root / "CANCELADAS").exists()
        assert not (rebuilt_root / "RPS").exists()


def test_documents_page_loads(client):
    response = client.get("/documents/view")
    assert response.status_code == 200
    assert "Grade operacional de NFS-e" in response.text
    assert 'lang="pt-BR"' in response.text
    assert "DD/MM/AAAA" in response.text
    assert "Consultar e baixar" in response.text
    assert "Aplicar filtros" in response.text
    assert "showSavedFilesToast" in response.text
    assert "notifySavedPath" in response.text


def test_sync_manual_route_delegates_to_real_download_flow(client, monkeypatch):
    captured = {}

    async def fake_run_download(self, filters=None, *, max_batches=None):
        captured["filters"] = filters
        return SyncResponse(
            success=True,
            message="ok",
            documents_found=0,
            documents_saved=0,
        )

    monkeypatch.setattr("app.services.nfse_service.NfseService.run_download", fake_run_download)

    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": "01/06/2026",
            "data_final": "15/06/2026",
            "tipo": "recebidas",
            "baixar_xml": True,
            "baixar_pdf": True,
        },
    )

    assert response.status_code == 200
    assert captured["filters"] is not None
    assert captured["filters"].query_type == "recebidas"
    assert captured["filters"].download_xml is True
    assert captured["filters"].download_pdf is True


def test_manual_sync_recebidas_saves_filtered_nfse_documents(client):
    start_date, end_date = _recent_period(7)
    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": start_date,
            "data_final": end_date,
            "tipo": "recebidas",
            "baixar_xml": True,
            "baixar_pdf": True,
        },
    )
    assert response.status_code == 200

    payload = response.json()
    assert payload["success"] is True
    assert payload["documents_found"] == 3
    assert payload["documents_saved"] == 6
    assert payload["storage_path"] == str(settings.get_storage_base_path() / "NFSE")
    assert payload["caminho_xml"]
    assert payload["caminho_pdf"]
    assert "NFSE\\RECEBIDAS\\XML" in payload["caminho_xml"]
    assert "NFSE\\RECEBIDAS\\PDF" in payload["caminho_pdf"]

    documents_response = client.get("/documents?document_family=NFSE&status=recebida&skip=0&limit=30")
    documents_payload = documents_response.json()

    assert documents_payload["total"] == 6
    assert {doc["document_family"] for doc in documents_payload["documents"]} == {"NFSE"}
    assert {doc["file_format"] for doc in documents_payload["documents"]} == {"XML", "PDF"}

    for document in documents_payload["documents"]:
        assert Path(document["file_path"]).exists()
        assert str(storage_manager.base_dir) in document["file_path"]


def test_saved_nfse_filenames_are_normalized_and_predictable(client):
    start_date, end_date = _recent_period(7)
    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": start_date,
            "data_final": end_date,
            "tipo": "recebidas",
            "baixar_xml": True,
            "baixar_pdf": False,
        },
    )

    assert response.status_code == 200
    documents_response = client.get("/documents?document_family=NFSE&status=recebida&skip=0&limit=10")
    documents_payload = documents_response.json()
    assert documents_payload["total"] >= 1
    first_file = documents_payload["documents"][0]["file_name"]
    assert first_file.startswith("NFSE-XML-")
    assert first_file.endswith(".xml")
    assert " " not in first_file
    assert "á" not in first_file.lower()


def test_second_sync_skips_existing_files(client):
    start_date, end_date = _recent_period(7)
    payload = {
        "data_inicial": start_date,
        "data_final": end_date,
        "tipo": "recebidas",
        "baixar_xml": True,
        "baixar_pdf": True,
    }

    first = client.post("/sync/manual", json=payload)
    second = client.post("/sync/manual", json=payload)

    assert first.status_code == 200
    assert second.status_code == 200
    second_payload = second.json()
    assert second_payload["documents_saved"] == 0
    assert second_payload["documents_skipped"] == 6
    assert len(second_payload["nfse_results"]) == 3
    assert {item["xml_status"] for item in second_payload["nfse_results"]} == {"already_existed"}
    assert {item["pdf_status"] for item in second_payload["nfse_results"]} == {"already_existed"}
    assert "ja estavam salvos" in second_payload["message"]


def test_manual_sync_default_type_is_recebidas(client):
    start_date, end_date = _recent_period(7)
    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": start_date,
            "data_final": end_date,
            "baixar_xml": True,
            "baixar_pdf": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert payload["documents_found"] == 3
    assert payload["documents_saved"] == 3

    documents_response = client.get("/documents?document_family=NFSE&status=recebida&skip=0&limit=20")
    documents_payload = documents_response.json()
    assert documents_payload["total"] == 3
    assert all(doc["status"] == "recebida" for doc in documents_payload["documents"])


def test_manual_sync_emitidas_flow_remains_available(client):
    start_date, end_date = _recent_period(7)
    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": start_date,
            "data_final": end_date,
            "tipo": "emitidas",
            "baixar_xml": True,
            "baixar_pdf": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert payload["documents_found"] == 2
    assert payload["documents_saved"] == 2

    documents_response = client.get("/documents?document_family=NFSE&status=emitida&skip=0&limit=20")
    documents_payload = documents_response.json()
    assert documents_payload["total"] == 2
    assert all(doc["status"] == "emitida" for doc in documents_payload["documents"])


def test_manual_sync_accepts_brazilian_dates(client):
    start_date, end_date = _recent_period(14)
    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": start_date,
            "data_final": end_date,
            "tipo": "recebidas",
            "baixar_xml": True,
            "baixar_pdf": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert payload["documents_found"] >= 3
    assert payload["documents_saved"] >= 3


def test_manual_sync_single_file_returns_folder_message(client):
    end_date = db_now().date()
    start_date = end_date - timedelta(days=2)
    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": start_date.strftime("%d/%m/%Y"),
            "data_final": end_date.strftime("%d/%m/%Y"),
            "tipo": "recebidas",
            "baixar_xml": True,
            "baixar_pdf": False,
            "termo_busca": "Alpha Facilities",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert payload["documents_found"] == 1
    assert payload["documents_saved"] == 1
    assert payload["caminho_xml"]
    assert payload["message"].startswith("XML salvo em:")


def test_filters_and_export_zip_work(client):
    start_date, end_date = _recent_period(7)
    client.post(
        "/sync/manual",
        json={
            "data_inicial": start_date,
            "data_final": end_date,
            "tipo": "recebidas",
            "baixar_xml": True,
            "baixar_pdf": True,
        },
    )

    filtered = client.get("/documents?document_family=NFSE&file_format=PDF&status=recebida&skip=0&limit=20")
    assert filtered.status_code == 200
    filtered_payload = filtered.json()
    assert filtered_payload["total"] == 3
    assert all(doc["document_family"] == "NFSE" for doc in filtered_payload["documents"])
    assert all(doc["file_format"] == "PDF" for doc in filtered_payload["documents"])

    export_response = client.get("/documents/export?document_family=NFSE&file_format=PDF&status=recebida")
    assert export_response.status_code == 200
    assert export_response.headers["content-type"].startswith("application/zip")

    export_paths = list(Path(settings.get_storage_base_path()).rglob("*.zip"))
    assert export_paths

    with zipfile.ZipFile(export_paths[0]) as archive:
        assert archive.namelist()


def test_documents_endpoints_accept_brazilian_dates_and_reject_invalid_ones(client):
    start_date, end_date = _recent_period(7)
    client.post(
        "/sync/manual",
        json={
            "data_inicial": start_date,
            "data_final": end_date,
            "tipo": "recebidas",
            "baixar_xml": True,
            "baixar_pdf": True,
        },
    )

    filtered = client.get(
        f"/documents?document_family=NFSE&date_from={start_date}&date_to={end_date}&status=recebida&skip=0&limit=20"
    )
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 6

    export_response = client.get(f"/documents/export?document_family=NFSE&date_from={start_date}&date_to={end_date}")
    assert export_response.status_code == 200
    assert export_response.headers["content-type"].startswith("application/zip")

    invalid_list = client.get("/documents?date_from=31/02/2026&skip=0&limit=20")
    assert invalid_list.status_code == 422
    assert invalid_list.json()["detail"] == "Data invalida. Use DD/MM/AAAA."

    invalid_export = client.get("/documents/export?date_to=31/02/2026")
    assert invalid_export.status_code == 422
    assert invalid_export.json()["detail"] == "Data invalida. Use DD/MM/AAAA."


def test_sync_rejects_without_xml_or_pdf(client):
    response = client.post("/sync/manual", json={"baixar_xml": False, "baixar_pdf": False})
    payload = response.json()
    assert response.status_code == 200
    assert payload["success"] is False
    assert payload["error_details"] == "DOWNLOAD_FORMAT_REQUIRED"


def test_sync_rejects_invalid_period(client):
    response = client.post(
        "/sync/manual",
        json={"data_inicial": "12/06/2026", "data_final": "01/06/2026", "baixar_xml": True},
    )
    payload = response.json()
    assert response.status_code == 200
    assert payload["success"] is False
    assert payload["error_details"] == "INVALID_DATE_RANGE"


def test_sync_rejects_period_over_30_days(client):
    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": "01/05/2026",
            "data_final": "12/06/2026",
            "tipo": "recebidas",
            "baixar_xml": True,
        },
    )
    payload = response.json()
    assert response.status_code == 200
    assert payload["success"] is False
    assert payload["error_details"] == "NFSE_PERIOD_TOO_LARGE"
    assert payload["message"] == "O periodo informado nao pode ser superior a 30 dias."


def test_manual_sync_real_no_documents_returns_completed_state_when_latest_nsu_has_no_docs(client, monkeypatch):
    settings.use_mock_sefaz = False
    settings.nfse_historical_recovery_enabled = False

    async def fake_list_documents(self, **kwargs):
        assert kwargs["query_type"] == "recebidas"
        assert kwargs["date_from"].isoformat() == "2026-07-01"
        assert kwargs["date_to"].isoformat() == "2026-07-07"
        assert kwargs["start_nsu"] == 0
        return NfseFetchResult(
            documents=[],
            start_nsu=kwargs["start_nsu"],
            end_nsu=kwargs["start_nsu"],
            batches_processed=1,
            last_nsu=kwargs["start_nsu"],
            next_nsu=kwargs["start_nsu"] + 1,
            reached_end=True,
            integration_status="real_official_distribution",
            documents_read=0,
            docs_in_period=0,
            api_documents_found=False,
            stop_reason="api_no_documents",
            adn_statuses=["NENHUM_DOCUMENTO_LOCALIZADO@404"],
        )

    monkeypatch.setattr("app.clients.nfse_client.NfseClient.list_documents", fake_list_documents)

    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": "01/07/2026",
            "data_final": "07/07/2026",
            "tipo": "recebidas",
            "baixar_xml": True,
            "baixar_pdf": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert payload["documents_found"] == 0
    assert payload["error_code"] is None
    assert payload["sync_state"] == "NFSE_SYNC_COMPLETED_UP_TO_LATEST_NSU"
    assert payload["period_from"] == "2026-07-01"
    assert payload["period_to"] == "2026-07-07"
    assert payload["details"]["result_code"] == "SYNC_COMPLETED_UP_TO_LATEST_NSU"
    assert payload["details"]["last_consumed_nsu_before"] == 0
    assert payload["details"]["last_consumed_nsu_after"] == 0
    assert payload["message"].startswith("Consulta concluida sem documentos")
    assert "sequencial por NSU" in payload["message"]


def test_historical_recovery_finds_older_period_without_moving_cursor_back(client, monkeypatch):
    settings.use_mock_sefaz = False
    settings.nfse_historical_recovery_enabled = True
    settings.nfse_historical_recovery_max_batches = 25
    settings.nfse_historical_recovery_start_nsu = "0"
    attempted_starts: list[int] = []

    session = SessionLocal()
    session.add(
        NfseCursorState(
            company_cnpj=settings.company_cnpj,
            query_type="recebidas",
            sefaz_env=settings.sefaz_env,
            last_consumed_nsu="000000000000100",
        )
    )
    session.commit()
    session.close()

    older_document = NfseRemoteDocument(
        document_id="nfse-june-old",
        number="20260601",
        series="A1",
        issue_date=datetime(2026, 6, 10, 9, 0),
        query_type="recebidas",
        issuer_name="Fornecedor Junho",
        issuer_cnpj="11111111000111",
        recipient_name="Empresa",
        recipient_cnpj=settings.company_cnpj,
        nsu=80,
        xml_content="<xml />",
    )

    async def fake_list_documents(self, **kwargs):
        attempted_starts.append(kwargs["start_nsu"])
        if kwargs["start_nsu"] == 101:
            return NfseFetchResult(
                documents=[],
                start_nsu=101,
                end_nsu=101,
                batches_processed=1,
                last_nsu=101,
                next_nsu=102,
                reached_end=True,
                integration_status="real_official_distribution",
                documents_read=0,
                docs_in_period=0,
                api_documents_found=False,
                stop_reason="api_no_documents",
                adn_statuses=["NENHUM_DOCUMENTO_LOCALIZADO@404"],
            )
        assert kwargs["start_nsu"] == 0
        assert kwargs["max_batches"] == 25
        return NfseFetchResult(
            documents=[older_document],
            start_nsu=0,
            end_nsu=80,
            batches_processed=8,
            last_nsu=80,
            next_nsu=81,
            reached_end=False,
            integration_status="real_official_distribution",
            documents_read=80,
            docs_in_period=1,
            api_documents_found=True,
            stop_reason="matching_documents_found",
            overall_date_min=older_document.issue_date,
            overall_date_max=older_document.issue_date,
            batch_date_min=older_document.issue_date,
            batch_date_max=older_document.issue_date,
            adn_documents_received=80,
            adn_statuses=["DOCUMENTOS_LOCALIZADOS@200"],
        )

    async def fake_persist_documents(self, documents, filters):
        assert documents == [older_document]
        xml_path = storage_manager.get_root_path() / "RECEBIDAS" / "XML" / "NFSE-XML-2026-06-01-900-EMPRESA.xml"
        return PersistStats(
            xml_saved=1,
            saved_paths=[xml_path],
            xml_paths=[xml_path],
            nfse_results=[
                {
                    "nfse_key": older_document.access_key or older_document.number,
                    "numero": older_document.number,
                    "tomador": older_document.recipient_name or "SEM_TOMADOR",
                    "data_emissao": "2026-06-01",
                    "xml_status": "new",
                    "pdf_status": "unavailable",
                    "pdf_unavailable_reason": "PDF nao solicitado nesta execucao.",
                }
            ],
        )

    monkeypatch.setattr("app.clients.nfse_client.NfseClient.list_documents", fake_list_documents)
    monkeypatch.setattr("app.services.nfse_service.NfseService._persist_documents", fake_persist_documents)

    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": "01/06/2026",
            "data_final": "25/06/2026",
            "tipo": "recebidas",
            "baixar_xml": True,
            "baixar_pdf": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert payload["documents_found"] == 1
    assert payload["xml_saved"] == 1
    assert payload["nfse_results"][0]["xml_status"] == "new"
    assert attempted_starts == [101, 0]
    assert payload["last_nsu"] == "100"
    assert payload["next_nsu"] == "101"
    assert payload["details"]["last_consumed_nsu_after"] == 100

    session = SessionLocal()
    cursor_state = session.query(NfseCursorState).filter(NfseCursorState.query_type == "recebidas").one()
    session.close()
    assert cursor_state.last_consumed_nsu == "000000000000100"


def test_manual_sync_returns_structured_ssl_error(client, monkeypatch):
    settings.use_mock_sefaz = False

    async def fake_list_documents(self, **kwargs):
        raise NfseSslError(
            "certificate verify failed",
            error_code="SSL_ERROR",
            details={"endpoint": "https://adn.nfse.gov.br/contribuintes/DFe/350000000000000"},
        )

    monkeypatch.setattr("app.clients.nfse_client.NfseClient.list_documents", fake_list_documents)

    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": "01/07/2026",
            "data_final": "07/07/2026",
            "tipo": "recebidas",
            "baixar_xml": True,
            "baixar_pdf": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is False
    assert payload["error_code"] == "SSL_ERROR"
    assert payload["error_details"] == "SSL_ERROR"
    assert payload["details"]["query_type"] == "recebidas"
    assert payload["details"]["date_from"] == "2026-07-01"
    assert payload["details"]["date_to"] == "2026-07-07"
    assert payload["details"]["exception_type"] == "NfseSslError"
    assert payload["details"]["technical_message"] == "certificate verify failed"
    assert payload["message"].startswith("Falha SSL/mTLS")


def test_manual_sync_returns_structured_client_error(client, monkeypatch):
    settings.use_mock_sefaz = False

    async def fake_list_documents(self, **kwargs):
        raise NfseClientError(
            "gateway timeout",
            error_code="API_HTTP_ERROR",
            details={"http_status": 504, "response_snippet": "upstream timeout"},
        )

    monkeypatch.setattr("app.clients.nfse_client.NfseClient.list_documents", fake_list_documents)

    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": "01/07/2026",
            "data_final": "07/07/2026",
            "tipo": "recebidas",
            "baixar_xml": True,
            "baixar_pdf": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is False
    assert payload["error_code"] == "API_HTTP_ERROR"
    assert payload["error_details"] == "API_HTTP_ERROR"
    assert payload["details"]["http_status"] == 504
    assert payload["details"]["response_snippet"] == "upstream timeout"
    assert payload["details"]["query_type"] == "recebidas"
    assert payload["details"]["date_from"] == "2026-07-01"
    assert payload["details"]["date_to"] == "2026-07-07"
    assert payload["message"] == "Nao foi possivel consultar o servico oficial da NFS-e."


def test_real_mode_uses_official_client_contract(client, monkeypatch):
    settings.use_mock_sefaz = False

    async def fake_list_documents(self, **kwargs):
        assert kwargs["query_type"] == "recebidas"
        return NfseFetchResult(
            documents=[],
            batches_processed=2,
            last_nsu=150,
            reached_end=True,
            integration_status="real_official_distribution",
            documents_read=100,
            docs_in_period=0,
            api_documents_found=True,
            stop_reason="docs_outside_period",
        )

    monkeypatch.setattr("app.clients.nfse_client.NfseClient.list_documents", fake_list_documents)

    start_date, end_date = _recent_period(7)
    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": start_date,
            "data_final": end_date,
            "tipo": "recebidas",
            "baixar_xml": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert payload["documents_found"] == 0
    assert payload["batches_processed"] == 2
    assert payload["last_nsu"] == "150"
    assert payload["integration_status"] == "real_official_distribution"
    assert payload["stop_reason"] == "docs_outside_period"
    assert "A API retornou documentos, mas nenhum deles pertencia ao periodo filtrado" in payload["message"]


def test_sequential_cursor_recovers_exact_july_window(client, monkeypatch):
    settings.use_mock_sefaz = False

    july_document = NfseRemoteDocument(
        document_id="nfse-july-1",
        number="9801",
        series="A1",
        issue_date=datetime(2026, 7, 4, 9, 0),
        query_type="recebidas",
        issuer_name="Fornecedor Julho",
        issuer_cnpj="11111111000111",
        recipient_name="Empresa",
        recipient_cnpj=settings.company_cnpj,
        nsu=400000000000123,
        xml_content="<xml />",
    )
    attempted_starts: list[int] = []
    session = SessionLocal()
    session.add(
        NfseCursorState(
            company_cnpj=settings.company_cnpj,
            query_type="recebidas",
            sefaz_env=settings.sefaz_env,
            last_consumed_nsu="399999999999999",
        )
    )
    session.commit()
    session.close()

    async def fake_list_documents(self, **kwargs):
        attempted_starts.append(kwargs["start_nsu"])
        assert kwargs["start_nsu"] == 400_000_000_000_000
        return NfseFetchResult(
            documents=[july_document],
            start_nsu=400_000_000_000_000,
            end_nsu=400_000_000_000_123,
            batches_processed=2,
            last_nsu=400_000_000_000_123,
            next_nsu=400_000_000_000_124,
            reached_end=False,
            integration_status="real_official_distribution",
            documents_read=5,
            docs_in_period=1,
            api_documents_found=True,
            stop_reason="matching_documents_found",
            overall_date_min=july_document.issue_date,
            overall_date_max=july_document.issue_date,
            batch_date_min=july_document.issue_date,
            batch_date_max=july_document.issue_date,
            adn_documents_received=5,
            adn_statuses=["DOCUMENTOS_LOCALIZADOS@200"],
        )

    async def fake_persist_documents(self, documents, filters):
        assert len(documents) == 1
        xml_path = storage_manager.get_root_path() / "RECEBIDAS" / "XML" / "2026" / "07" / "NFSE.xml"
        return PersistStats(
            xml_saved=1,
            saved_paths=[xml_path],
            xml_paths=[xml_path],
        )

    monkeypatch.setattr("app.clients.nfse_client.NfseClient.list_documents", fake_list_documents)
    monkeypatch.setattr("app.services.nfse_service.NfseService._persist_documents", fake_persist_documents)

    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": "2026-07-02",
            "data_final": "2026-07-08",
            "tipo": "recebidas",
            "baixar_xml": True,
            "baixar_pdf": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert payload["documents_found"] == 1
    assert payload["documents_saved"] == 1
    assert payload["batches_processed"] == 2
    assert payload["stop_reason"] == "matching_documents_found"
    assert payload["error_code"] is None
    assert payload["sync_state"] == "NFSE_SYNC_PARTIAL_BATCH_LIMIT_REACHED"
    assert payload["details"]["start_nsu"] == 400000000000000
    assert payload["details"]["last_consumed_nsu_before"] == 399999999999999
    assert payload["details"]["last_consumed_nsu_after"] == 400000000000123
    assert payload["details"]["documents_received_from_adn"] == 5
    assert attempted_starts == [400_000_000_000_000]


def test_inactivity_warning_state_when_cursor_is_stale(client, monkeypatch):
    settings.use_mock_sefaz = False
    session = SessionLocal()
    session.add(
        NfseCursorState(
            company_cnpj=settings.company_cnpj,
            query_type="recebidas",
            sefaz_env=settings.sefaz_env,
            last_consumed_nsu="000000000000321",
            updated_at=datetime(2026, 4, 1, 12, 0),
        )
    )
    session.commit()
    session.close()

    async def fake_list_documents(self, **kwargs):
        return NfseFetchResult(
            documents=[],
            start_nsu=kwargs["start_nsu"],
            end_nsu=kwargs["start_nsu"],
            batches_processed=1,
            last_nsu=kwargs["start_nsu"],
            next_nsu=kwargs["start_nsu"] + 1,
            reached_end=True,
            integration_status="real_official_distribution",
            documents_read=0,
            docs_in_period=0,
            api_documents_found=False,
            stop_reason="api_no_documents",
            adn_statuses=["NENHUM_DOCUMENTO_LOCALIZADO@404"],
        )

    async def fake_persist_documents(self, documents, filters):
        return PersistStats()

    monkeypatch.setattr("app.clients.nfse_client.NfseClient.list_documents", fake_list_documents)
    monkeypatch.setattr("app.services.nfse_service.NfseService._persist_documents", fake_persist_documents)

    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": "2026-07-02",
            "data_final": "2026-07-08",
            "tipo": "recebidas",
            "baixar_xml": True,
            "baixar_pdf": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert payload["error_code"] is None
    assert payload["sync_state"] == "NFSE_SYNC_CERTIFICATE_INACTIVITY_WARNING"
    assert payload["details"]["result_code"] == "SYNC_CERTIFICATE_INACTIVITY_WARNING"
    assert payload["details"]["inactivity_warning"] is not None
    assert "mais de 60 dias sem consulta" in payload["message"]


def test_partial_batch_limit_state_when_period_has_not_been_reached_yet(client, monkeypatch):
    settings.use_mock_sefaz = False

    async def fake_list_documents(self, **kwargs):
        issue_date = datetime(2026, 6, 25, 9, 0)
        return NfseFetchResult(
            documents=[],
            start_nsu=kwargs["start_nsu"],
            end_nsu=kwargs["start_nsu"] + 10,
            batches_processed=1,
            last_nsu=kwargs["start_nsu"] + 10,
            next_nsu=kwargs["start_nsu"] + 11,
            reached_end=False,
            integration_status="real_official_distribution",
            documents_read=10,
            docs_in_period=0,
            api_documents_found=True,
            stop_reason="max_batches_reached",
            overall_date_min=issue_date,
            overall_date_max=issue_date,
            batch_date_min=issue_date,
            batch_date_max=issue_date,
            adn_documents_received=10,
            filtered_out_by_date=10,
            adn_statuses=["DOCUMENTOS_LOCALIZADOS@200"],
        )

    async def fake_persist_documents(self, documents, filters):
        return PersistStats()

    monkeypatch.setattr("app.clients.nfse_client.NfseClient.list_documents", fake_list_documents)
    monkeypatch.setattr("app.services.nfse_service.NfseService._persist_documents", fake_persist_documents)

    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": "2026-07-02",
            "data_final": "2026-07-08",
            "tipo": "emitidas",
            "baixar_xml": True,
            "baixar_pdf": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert payload["error_code"] is None
    assert payload["sync_state"] == "NFSE_SYNC_PARTIAL_BATCH_LIMIT_REACHED"
    assert payload["details"]["result_code"] == "SYNC_PARTIAL_BATCH_LIMIT_REACHED"
    assert payload["batches_processed"] >= 1


def test_rate_limit_response_creates_local_block_and_returns_release_time(client, monkeypatch):
    settings.use_mock_sefaz = False
    blocked_until = db_now() + timedelta(minutes=5)

    async def fake_list_documents(self, **kwargs):
        raise NfseRateLimitError(
            endpoint="https://adn.nfse.gov.br/contribuintes/DFe/0",
            blocked_until=blocked_until,
            retry_after_seconds=300,
            retry_after_header="300",
        )

    monkeypatch.setattr("app.clients.nfse_client.NfseClient.list_documents", fake_list_documents)
    start_date, end_date = _recent_period(3)

    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": start_date,
            "data_final": end_date,
            "tipo": "recebidas",
            "baixar_xml": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is False
    assert payload["error_details"] == "NFSE_RATE_LIMITED"
    assert payload["blocked_until"] is not None
    assert "Aguarde ate" in payload["message"]

    session = SessionLocal()
    app_state = (
        session.query(AppState)
        .filter(AppState.mode == "REAL", AppState.last_error_code == "NFSE_RATE_LIMITED")
        .order_by(AppState.id.desc())
        .first()
    )
    assert app_state is not None
    assert app_state.local_blocked_until is not None
    assert app_state.last_error_code == "NFSE_RATE_LIMITED"
    session.close()


def test_local_rate_limit_block_prevents_new_remote_call(client, monkeypatch):
    settings.use_mock_sefaz = False
    session = SessionLocal()
    app_state = AppState(
        company_cnpj=settings.company_cnpj or None,
        mode=settings.runtime_mode(),
        sefaz_env=settings.sefaz_env,
        last_nsu="000000000000000",
        last_max_nsu="000000000000000",
        last_nsu_consumed="000000000000000",
        last_max_nsu_seen="000000000000000",
        last_message="Rate limit anterior",
        local_blocked_until=db_now() + timedelta(minutes=5),
        last_error_code="NFSE_RATE_LIMITED",
        last_sync_state="NFSE_RATE_LIMITED",
        state_updated_at=db_now(),
    )
    session.add(app_state)
    session.commit()
    session.close()

    called = False

    async def fake_list_documents(self, **kwargs):
        nonlocal called
        called = True
        return NfseFetchResult(documents=[])

    monkeypatch.setattr("app.clients.nfse_client.NfseClient.list_documents", fake_list_documents)
    start_date, end_date = _recent_period(3)
    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": start_date,
            "data_final": end_date,
            "tipo": "recebidas",
            "baixar_xml": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is False
    assert payload["error_details"] == "NFSE_RATE_LIMITED"
    assert "Aguarde ate" in payload["message"]
    assert called is False


def test_rate_limit_persists_files_and_keeps_next_nsu_after_processed_batch(client, monkeypatch):
    settings.use_mock_sefaz = False
    blocked_until = db_now() + timedelta(minutes=10)

    async def fake_list_documents(self, **kwargs):
        kwargs["progress_callback"](
            NfseBatchProgress(
                batch_number=1,
                batch_documents=50,
                last_nsu=50,
                next_nsu=51,
                batch_date_min=datetime(2026, 6, 1, 9, 0),
                batch_date_max=datetime(2026, 6, 2, 9, 0),
                documents_read=50,
                documents_in_period=0,
            )
        )
        raise NfseRateLimitError(
            endpoint="https://adn.nfse.gov.br/contribuintes/DFe/51",
            blocked_until=blocked_until,
            retry_after_seconds=600,
            retry_after_header="600",
        )

    monkeypatch.setattr("app.clients.nfse_client.NfseClient.list_documents", fake_list_documents)

    start_date, end_date = _recent_period(3)
    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": start_date,
            "data_final": end_date,
            "tipo": "recebidas",
            "baixar_xml": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is False
    assert payload["batches_processed"] == 1
    assert payload["last_nsu"] == "000000000000050"
    assert payload["next_nsu"] == "000000000000051"
    assert payload["blocked_reason"] == "HTTP 429 - limite temporario da API oficial NFS-e"

    state_file = settings.get_nfse_state_dir() / f"last_nsu_{settings.company_cnpj}_recebidas_{settings.sefaz_env}.json"
    rate_limit_file = settings.get_nfse_state_dir() / f"rate_limit_{settings.company_cnpj}_{settings.sefaz_env}.json"

    assert state_file.exists()
    assert rate_limit_file.exists()

    state_payload = json.loads(state_file.read_text(encoding="utf-8"))
    rate_limit_payload = json.loads(rate_limit_file.read_text(encoding="utf-8"))

    assert state_payload["last_nsu"] == 50
    assert state_payload["next_nsu"] == 51
    assert state_payload["rate_limited"] is True
    assert rate_limit_payload["blocked"] is True
    assert rate_limit_payload["last_status"] == 429


def test_second_real_execution_uses_updated_sequential_cursor(client, monkeypatch):
    settings.use_mock_sefaz = False
    start_nsus: list[int] = []

    async def fake_list_documents(self, **kwargs):
        start_nsus.append(kwargs["start_nsu"])
        if len(start_nsus) == 1:
            return NfseFetchResult(
                documents=[],
                batches_processed=1,
                last_nsu=50,
                next_nsu=51,
                documents_read=50,
                docs_in_period=0,
                api_documents_found=True,
                stop_reason="max_batches_reached",
                integration_status="real_official_distribution",
            )
        return NfseFetchResult(
            documents=[],
            batches_processed=1,
            last_nsu=60,
            next_nsu=61,
            documents_read=10,
            docs_in_period=0,
            api_documents_found=True,
            stop_reason="max_batches_reached",
            integration_status="real_official_distribution",
        )

    monkeypatch.setattr("app.clients.nfse_client.NfseClient.list_documents", fake_list_documents)

    start_date, end_date = _recent_period(3)
    request_payload = {
        "data_inicial": start_date,
        "data_final": end_date,
        "tipo": "recebidas",
        "baixar_xml": True,
    }

    first = client.post("/sync/manual", json=request_payload)
    second = client.post("/sync/manual", json=request_payload)

    assert first.status_code == 200
    assert second.status_code == 200
    assert start_nsus == [0, 51]

    state_file = settings.get_nfse_state_dir() / f"last_nsu_{settings.company_cnpj}_recebidas_{settings.sefaz_env}.json"
    state_payload = json.loads(state_file.read_text(encoding="utf-8"))
    assert state_payload["last_nsu"] == 60
    assert state_payload["next_nsu"] == 61
    assert state_payload["docs_lidos_total_historico"] >= 60

    session = SessionLocal()
    cursor_state = session.query(NfseCursorState).filter(NfseCursorState.query_type == "recebidas").one()
    session.close()
    assert cursor_state.last_consumed_nsu == "000000000000060"


def test_old_batches_return_progress_message_instead_of_generic_no_notes(client, monkeypatch):
    settings.use_mock_sefaz = False

    async def fake_list_documents(self, **kwargs):
        return NfseFetchResult(
            documents=[],
            batches_processed=1,
            last_nsu=50,
            next_nsu=51,
            documents_read=50,
            docs_in_period=0,
            api_documents_found=True,
            stop_reason="max_batches_reached",
            integration_status="real_official_distribution",
            overall_date_min=datetime(2022, 12, 1, 10, 38, 20),
            overall_date_max=datetime(2022, 12, 19, 8, 47, 1),
            batch_date_min=datetime(2022, 12, 1, 10, 38, 20),
            batch_date_max=datetime(2022, 12, 19, 8, 47, 1),
        )

    monkeypatch.setattr("app.clients.nfse_client.NfseClient.list_documents", fake_list_documents)

    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": "06/06/2026",
            "data_final": "12/06/2026",
            "tipo": "recebidas",
            "baixar_xml": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert payload["sync_state"] == "NFSE_SYNC_PARTIAL_BATCH_LIMIT_REACHED"
    assert payload["progress_status"] == "ainda_nao_alcancou_periodo"
    assert "A consulta da API ainda esta em documentos antigos" in payload["message"]
    assert "Ultimo lote lido: 2022-12-01 ate 2022-12-19" in payload["progress_message"]

    progress_file = settings.get_nfse_state_dir() / f"sync_progress_{settings.company_cnpj}_recebidas_{settings.sefaz_env}.json"
    assert progress_file.exists()
    progress_payload = json.loads(progress_file.read_text(encoding="utf-8"))
    assert progress_payload["status"] == "ainda_nao_alcancou_periodo"
    assert progress_payload["next_nsu"] == 51


def test_home_page_disables_button_and_shows_rate_limit_banner(client):
    session = SessionLocal()
    app_state = AppState(
        company_cnpj=settings.company_cnpj or None,
        mode=settings.runtime_mode(),
        sefaz_env=settings.sefaz_env,
        last_nsu="000000000000000",
        last_max_nsu="000000000000000",
        last_nsu_consumed="000000000000000",
        last_max_nsu_seen="000000000000000",
        last_message="Rate limit anterior",
        local_blocked_until=db_now() + timedelta(minutes=5),
        last_error_code="NFSE_RATE_LIMITED",
        last_sync_state="NFSE_RATE_LIMITED",
        state_updated_at=db_now(),
    )
    session.add(app_state)
    session.commit()
    session.close()

    response = client.get("/")
    assert response.status_code == 200
    assert 'id="syncButton"' in response.text
    assert "disabled" in response.text
    assert "Nova tentativa disponivel apos" in response.text
    assert "Contagem regressiva" in response.text


def test_home_page_shows_incremental_progress_message(client):
    progress_file = settings.get_nfse_state_dir() / f"sync_progress_{settings.company_cnpj}_recebidas_{settings.sefaz_env}.json"
    progress_file.parent.mkdir(parents=True, exist_ok=True)
    progress_file.write_text(
        json.dumps(
            {
                "cnpj": settings.company_cnpj,
                "tipo": "recebidas",
                "ambiente": settings.sefaz_env,
                "periodo_desejado_inicio": "2026-06-06",
                "periodo_desejado_fim": "2026-06-12",
                "ultimo_intervalo_lido_inicio": "2022-12-01T10:38:20",
                "ultimo_intervalo_lido_fim": "2022-12-19T08:47:01",
                "next_nsu": 51,
                "status": "ainda_nao_alcancou_periodo",
                "updated_at": db_now().isoformat(),
            },
            ensure_ascii=True,
        ),
        encoding="utf-8",
    )

    response = client.get("/")
    assert response.status_code == 200
    assert "Ultimo lote lido: 2022-12-01 ate 2022-12-19" in response.text
    assert "A consulta sob demanda ainda nao alcancou o periodo desejado" in response.text


def test_shared_lock_file_blocks_manual_sync_without_remote_call(client, monkeypatch):
    settings.use_mock_sefaz = False
    lock_service = LockService()
    acquired, record = lock_service.acquire(
        query_type="recebidas",
        date_from=datetime(2026, 6, 10).date(),
        date_to=datetime(2026, 6, 12).date(),
    )
    assert acquired is True

    called = False

    async def fake_list_documents(self, **kwargs):
        nonlocal called
        called = True
        return NfseFetchResult(documents=[])

    monkeypatch.setattr("app.clients.nfse_client.NfseClient.list_documents", fake_list_documents)

    try:
        start_date, end_date = _recent_period(3)
        response = client.post(
            "/sync/manual",
            json={
                "data_inicial": start_date,
                "data_final": end_date,
                "tipo": "recebidas",
                "baixar_xml": True,
            },
        )
    finally:
        lock_service.release(record.token)

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is False
    assert payload["error_details"] == "NFSE_QUERY_ALREADY_RUNNING"
    assert payload["message"].startswith(
        "Download bloqueado: sincronização anterior ainda em andamento."
    )
    assert "Usuario:" in payload["message"]
    assert called is False


def test_stale_lock_is_released_before_manual_sync(client, monkeypatch):
    lock_service = LockService()
    acquired, record = lock_service.acquire(
        query_type="recebidas",
        date_from=datetime(2026, 6, 10).date(),
        date_to=datetime(2026, 6, 12).date(),
    )
    assert acquired is True

    stale_payload = record.to_payload()
    stale_payload["started_at"] = (db_now() - timedelta(minutes=15)).isoformat()
    stale_payload["expires_at"] = (db_now() + timedelta(minutes=15)).isoformat()
    lock_service.lock_file.write_text(json.dumps(stale_payload, ensure_ascii=True, indent=2), encoding="utf-8")

    called = False

    async def fake_run_manual_nfse_sync(db, payload):
        nonlocal called
        called = True
        return SyncResponse(
            success=True,
            message="ok",
            documents_found=0,
            documents_saved=0,
        )

    monkeypatch.setattr("app.routers.sync.run_manual_nfse_sync", fake_run_manual_nfse_sync)

    try:
        start_date, end_date = _recent_period(3)
        response = client.post(
            "/sync/manual",
            json={
                "data_inicial": start_date,
                "data_final": end_date,
                "tipo": "recebidas",
                "baixar_xml": True,
            },
        )
    finally:
        lock_service.force_release_all_locks()

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert called is True
    assert lock_service.lock_file.exists() is False


def test_lock_status_endpoint_reports_current_lock(client):
    lock_service = LockService()
    acquired, record = lock_service.acquire(
        query_type="recebidas",
        date_from=datetime(2026, 6, 10).date(),
        date_to=datetime(2026, 6, 12).date(),
    )
    assert acquired is True

    try:
        response = client.get("/api/sync/lock-status")
    finally:
        lock_service.force_release_all_locks()

    assert response.status_code == 200
    payload = response.json()
    assert payload["locked"] is True
    assert payload["acquired_at"] is not None
    assert payload["age_minutes"] >= 0


def test_download_endpoint_starts_job_and_reports_status(client, monkeypatch):
    async def fake_run_manual_nfse_sync(db, payload):
        await asyncio.sleep(0)
        return SyncResponse(
            success=True,
            message="ok",
            documents_found=3,
            documents_saved=2,
            documents_failed=0,
            warnings=[],
        )

    monkeypatch.setattr("app.routers.sync.run_manual_nfse_sync", fake_run_manual_nfse_sync)

    response = client.post(
        "/api/sync/download",
        json={
            "date_from": "2026-07-05",
            "date_to": "2026-07-07",
        },
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["status"] == "started"
    assert payload["message"] == "Download initiated"
    job_id = payload["job_id"]

    status_payload = None
    for _ in range(20):
        status_response = client.get(f"/api/sync/download/{job_id}")
        assert status_response.status_code == 200
        status_payload = status_response.json()
        if status_payload["status"] != "running":
            break
        time.sleep(0.05)

    assert status_payload is not None
    assert status_payload["job_id"] == job_id
    assert status_payload["status"] == "done"
    assert status_payload["downloaded"] == 2
    assert status_payload["errors"] == []
    assert status_payload["started_at"] is not None
    assert status_payload["finished_at"] is not None


def test_download_endpoint_validates_date_range(client):
    too_large = client.post(
        "/api/sync/download",
        json={
            "date_from": "2026-06-01",
            "date_to": "2026-07-15",
        },
    )
    assert too_large.status_code == 422
    assert too_large.json()["detail"] == "Date range too large. Maximum is 31 days per request."

    reversed_range = client.post(
        "/api/sync/download",
        json={
            "date_from": "2026-07-07",
            "date_to": "2026-07-05",
        },
    )
    assert reversed_range.status_code == 422


def test_backend_guard_rejects_concurrent_clicks(client):
    acquired = NFSE_SYNC_GUARD.acquire(blocking=False)
    assert acquired is True
    try:
        start_date, end_date = _recent_period(3)
        response = client.post(
            "/sync/manual",
            json={
                "data_inicial": start_date,
                "data_final": end_date,
                "tipo": "recebidas",
                "baixar_xml": True,
            },
        )
    finally:
        NFSE_SYNC_GUARD.release()

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is False
    assert payload["error_details"] == "NFSE_QUERY_ALREADY_RUNNING"
    assert payload["message"] == "Ja existe uma consulta em andamento."


def test_real_flow_advances_multiple_batches_until_first_match(monkeypatch):
    settings.use_mock_sefaz = False
    settings.nfse_stop_after_first_match = True
    settings.nfse_real_max_batches = 10
    settings.nfse_real_max_docs_per_run = 200
    settings.nfse_max_empty_filter_batches = 5
    client = NfseClient(use_mock=False)

    class _DummyContext:
        def __enter__(self):
            return ("cert.pem", "key.pem")

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(client.cert_handler, "temporary_cert_tuple", lambda: _DummyContext())

    class _DummySession:
        def __init__(self):
            self.headers = {}

    monkeypatch.setattr("app.clients.nfse_client.requests.Session", _DummySession)

    payloads = [
        {"StatusProcessamento": "DOCUMENTOS_LOCALIZADOS", "LoteDFe": [{"NSU": 150}]},
        {"StatusProcessamento": "DOCUMENTOS_LOCALIZADOS", "LoteDFe": [{"NSU": 200}]},
    ]
    scans = [
        NfseBatchScan(
            all_documents=[
                NfseRemoteDocument(
                    document_id="old-1",
                    number="1",
                    series=None,
                    issue_date=datetime(2026, 5, 1, 9, 0),
                    query_type="recebidas",
                    issuer_name="Fornecedor Antigo",
                    issuer_cnpj="11111111000111",
                    recipient_name="Empresa",
                    recipient_cnpj="09020873000130",
                )
            ],
            filtered_documents=[],
            min_issue_date=datetime(2026, 5, 1, 9, 0),
            max_issue_date=datetime(2026, 5, 1, 9, 0),
        ),
        NfseBatchScan(
            all_documents=[
                NfseRemoteDocument(
                    document_id="match-1",
                    number="2",
                    series=None,
                    issue_date=datetime(2026, 6, 10, 9, 0),
                    query_type="recebidas",
                    issuer_name="Fornecedor Atual",
                    issuer_cnpj="22222222000122",
                    recipient_name="Empresa",
                    recipient_cnpj="09020873000130",
                    xml_content="<xml/>",
                )
            ],
            filtered_documents=[
                NfseRemoteDocument(
                    document_id="match-1",
                    number="2",
                    series=None,
                    issue_date=datetime(2026, 6, 10, 9, 0),
                    query_type="recebidas",
                    issuer_name="Fornecedor Atual",
                    issuer_cnpj="22222222000122",
                    recipient_name="Empresa",
                    recipient_cnpj="09020873000130",
                    xml_content="<xml/>",
                )
            ],
            min_issue_date=datetime(2026, 6, 10, 9, 0),
            max_issue_date=datetime(2026, 6, 10, 9, 0),
        ),
    ]

    monkeypatch.setattr(client, "_request_distribution_batch", lambda session, cert_tuple, nsu: payloads.pop(0))
    monkeypatch.setattr(client, "_scan_distribution_batch", lambda **kwargs: scans.pop(0))

    result = client._fetch_distribution_batches_sync(
        "recebidas",
        datetime(2026, 6, 9).date(),
        datetime(2026, 6, 12).date(),
        None,
        100,
        10,
    )

    assert result.batches_processed == 2
    assert result.documents_read == 2
    assert len(result.documents) == 1
    assert result.stop_reason == "first_match_found"


def test_real_flow_stops_by_safe_empty_filter_limit(monkeypatch):
    settings.use_mock_sefaz = False
    settings.nfse_stop_after_first_match = False
    settings.nfse_real_max_batches = 10
    settings.nfse_real_max_docs_per_run = 200
    settings.nfse_max_empty_filter_batches = 2
    client = NfseClient(use_mock=False)

    class _DummyContext:
        def __enter__(self):
            return ("cert.pem", "key.pem")

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(client.cert_handler, "temporary_cert_tuple", lambda: _DummyContext())

    class _DummySession:
        def __init__(self):
            self.headers = {}

    monkeypatch.setattr("app.clients.nfse_client.requests.Session", _DummySession)

    payloads = [
        {"StatusProcessamento": "DOCUMENTOS_LOCALIZADOS", "LoteDFe": [{"NSU": 150}]},
        {"StatusProcessamento": "DOCUMENTOS_LOCALIZADOS", "LoteDFe": [{"NSU": 200}]},
    ]
    scan = NfseBatchScan(
        all_documents=[
            NfseRemoteDocument(
                document_id="old-1",
                number="1",
                series=None,
                issue_date=datetime(2026, 6, 20, 9, 0),
                query_type="recebidas",
                issuer_name="Fornecedor Antigo",
                issuer_cnpj="11111111000111",
                recipient_name="Empresa",
                recipient_cnpj="09020873000130",
            )
        ],
        filtered_documents=[],
        min_issue_date=datetime(2026, 6, 20, 9, 0),
        max_issue_date=datetime(2026, 6, 20, 9, 0),
    )
    scans = [scan, scan]

    monkeypatch.setattr(client, "_request_distribution_batch", lambda session, cert_tuple, nsu: payloads.pop(0))
    monkeypatch.setattr(client, "_scan_distribution_batch", lambda **kwargs: scans.pop(0))

    result = client._fetch_distribution_batches_sync(
        "recebidas",
        datetime(2026, 6, 9).date(),
        datetime(2026, 6, 12).date(),
        None,
        100,
        10,
    )

    assert result.batches_processed == 2
    assert result.documents_read == 2
    assert len(result.documents) == 0
    assert result.stop_reason == "max_empty_filter_batches_reached"


def _compressed_nfse_item(xml: str, nsu: int = 153) -> dict:
    return {
        "TipoDocumento": "NFSE",
        "NSU": nsu,
        "ArquivoXml": base64.b64encode(gzip.compress(xml.encode("utf-8"))).decode("ascii"),
    }


def test_parser_keeps_roles_separate_and_classifies_recebida():
    settings.use_mock_sefaz = False
    settings.company_cnpj = "12345678000195"
    client = NfseClient(use_mock=False)
    xml = """
    <NFSe>
      <infNFSe Id="NFSE123">
        <nNFSe>789</nNFSe>
        <dhEmi>2026-06-10T09:30:00</dhEmi>
        <dCompet>2026-06</dCompet>
        <prest><CNPJ>11111111000111</CNPJ><xNome>Fornecedor Correto</xNome></prest>
        <toma><CNPJ>12345678000195</CNPJ><xNome>Empresa Consulta</xNome></toma>
        <interm><CNPJ>22222222000122</CNPJ><xNome>Intermediario Real</xNome></interm>
        <vServ>1500.25</vServ>
        <xMun>Belo Horizonte</xMun>
      </infNFSe>
    </NFSe>
    """

    document = client._parse_distribution_document(_compressed_nfse_item(xml))

    assert document.query_type == "recebidas"
    assert document.issuer_cnpj == "11111111000111"
    assert document.recipient_cnpj == "12345678000195"
    assert document.intermediary_cnpj == "22222222000122"
    assert document.service_value == "1500.25"
    assert document.city == "Belo Horizonte"


def test_parser_marks_document_indefinido_when_query_cnpj_is_absent():
    settings.use_mock_sefaz = False
    settings.company_cnpj = "12345678000195"
    client = NfseClient(use_mock=False)
    xml = """
    <NFSe>
      <infNFSe>
        <nNFSe>790</nNFSe>
        <dhEmi>2026-06-10T09:30:00</dhEmi>
        <prest><CNPJ>11111111000111</CNPJ><xNome>Fornecedor</xNome></prest>
        <toma><CNPJ>33333333000133</CNPJ><xNome>Outro Tomador</xNome></toma>
      </infNFSe>
    </NFSe>
    """

    document = client._parse_distribution_document(_compressed_nfse_item(xml, nsu=154))

    assert document.query_type == "indefinido"
    assert document.issuer_cnpj == "11111111000111"
    assert document.recipient_cnpj == "33333333000133"
    assert document.intermediary_cnpj is None
    assert document.classification_reason == "cnpj_consulta_nao_encontrado_nos_papeis_principais"


def test_documents_outside_requested_period_do_not_save_final_files(client, monkeypatch):
    settings.use_mock_sefaz = False
    settings.nfse_save_all_received_dfes = True
    settings.nfse_enable_pdf_fallback = True

    async def fake_list_documents(self, **kwargs):
        return NfseFetchResult(
            documents=[],
            batches_processed=1,
            last_nsu=153,
            next_nsu=154,
            integration_status="real_official_distribution",
            documents_read=1,
            docs_in_period=0,
            stop_reason="docs_outside_period",
            api_documents_found=True,
            batch_date_min=datetime(2023, 1, 15, 9, 0),
            batch_date_max=datetime(2023, 1, 15, 9, 0),
            overall_date_min=datetime(2023, 1, 15, 9, 0),
            overall_date_max=datetime(2023, 1, 15, 9, 0),
            documents_outside_period=1,
        )

    monkeypatch.setattr("app.clients.nfse_client.NfseClient.list_documents", fake_list_documents)

    response = client.post(
        "/sync/manual",
        json={
            "data_inicial": "06/06/2026",
            "data_final": "12/06/2026",
            "tipo": "recebidas",
            "baixar_xml": True,
            "baixar_pdf": True,
        },
    )

    payload = response.json()
    assert response.status_code == 200
    assert payload["xml_saved"] == 0
    assert payload["pdf_saved"] == 0
    assert payload["docs_in_period"] == 0
    db = SessionLocal()
    try:
        assert db.query(Document).filter(Document.nsu == "000000000000153").count() == 0
    finally:
        db.close()


async def test_worker_starts_and_stops_before_remote_call_when_rate_limited(monkeypatch):
    settings.use_mock_sefaz = False
    settings.nfse_background_sync_enabled = True
    worker = NfseSyncWorker()
    called = False
    StateService().save_rate_limit(
        company_cnpj=settings.company_cnpj,
        environment=settings.sefaz_env,
        blocked_until=db_now() + timedelta(minutes=15),
        reason="teste rate limit",
        last_status=429,
        endpoint="https://example.test/DFe/153",
        retry_after_seconds=900,
    )

    async def forbidden_run_download(self, *args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("Worker nao deveria chamar a API durante rate limit ativo")

    monkeypatch.setattr("app.services.nfse_service.NfseService.run_download", forbidden_run_download)

    await worker.start(SyncRequest(data_inicial="06/06/2026", data_final="12/06/2026", tipo="recebidas"))
    await asyncio.sleep(0.05)
    status = worker.status()
    await worker.shutdown()

    assert called is False
    assert status["status"] == "bloqueado"
    assert status["blocked_until"] is not None

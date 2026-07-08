"""Basic smoke tests for startup and the NFS-e home page."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app


@pytest.fixture
def client():
    original_use_mock = settings.use_mock_sefaz
    original_api_base = settings.nfse_api_base_url
    settings.use_mock_sefaz = True
    settings.nfse_api_base_url = ""
    with TestClient(app) as test_client:
        yield test_client
    settings.use_mock_sefaz = original_use_mock
    settings.nfse_api_base_url = original_api_base


def test_health_check(client):
    response = client.get("/health")
    assert response.status_code == 200

    data = response.json()
    assert data["status"] == "ok"
    assert data["mode"] == "MOCK"
    assert data["port"] == 8001
    assert "cert_status" in data
    assert "cert_expires" in data
    assert "cert_subject_cnpj" in data
    assert data["sefaz_env"] == "homologacao"
    assert data["sefaz_tp_amb"] == "2"
    assert data["sefaz_endpoint"]
    assert data["danfse_endpoint"]
    assert data["danfse_hard_dependency"] is False
    assert data["pdf_generation_mode"]
    assert data["storage_path"] == str(settings.get_storage_base_path())
    assert data["storage"]["required_folders_exist"] is True
    assert data["storage"]["writable"] is True
    assert data["storage_audit"]["clean"] is True
    assert data["certificate_runtime"]["runtime_dir"]
    assert data["certificate_runtime"]["cert_path"]
    assert data["certificate_runtime"]["key_path"]
    assert data["logging"]["log_file"] == str(Path(settings.log_file))
    assert data["logging"]["log_writable"] is True
    assert data["safety"]["max_files_per_operation"] == 50


def test_startup_writes_log_file(client):
    response = client.get("/health")
    assert response.status_code == 200

    log_file = Path(settings.log_file)
    startup_log = settings.get_storage_logs_dir() / "startup.log"
    assert log_file.exists()
    assert startup_log.exists()
    content = log_file.read_text(encoding="utf-8")
    startup_content = startup_log.read_text(encoding="utf-8")
    assert "Inicializando bootstrap da aplicacao" in content
    assert "Ambiente ativo=HOMOLOGACAO endpoint=" in content
    assert "DANFSe legacy API scheduled for discontinuation on 2026-07-15" in content
    assert "cert_status=" in content
    assert "Servidor preparado em http://127.0.0.1:8001 [MOCK]" in content
    assert "[STARTUP] Verifying NFSE storage structure..." in startup_content
    assert "[STARTUP] Storage structure ready." in startup_content


def test_root_page_renders_nfse_filters(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Download rapido de NFS-e" in response.text
    assert "NFS-e recebidas" in response.text
    assert 'lang="pt-BR"' in response.text
    assert "DD/MM/AAAA" in response.text
    assert "Nome, CNPJ ou CPF do emitente ou tomador" in response.text
    assert "Tipo" in response.text
    assert str(settings.get_storage_base_path() / "NFSE") in response.text
    assert "Consultar e baixar" in response.text
    assert "Abrir grade" in response.text
    assert "O periodo informado nao pode ser superior a 30 dias." in response.text
    assert "Ultimas NFS-e salvas" in response.text
    assert "showSaveToast" in response.text
    assert "notifySavedPath" in response.text
    assert "Cada execucao e independente" in response.text


def test_root_page_still_renders_in_real_mode(client):
    settings.use_mock_sefaz = False
    response = client.get("/")
    assert response.status_code == 200
    assert "Integracao oficial documentada em" in response.text
    assert "Fluxo principal: NFS-e recebidas pelo CNPJ do certificado." in response.text

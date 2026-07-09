"""
Tests for PKCS#12 certificate handling.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
import pytest

from app.cert_handler import CertificateHandler
from app.clients.nfse_client import NfseClient, NfseSslError


def _create_test_pfx(tmp_path: Path, password: str, *, owner_cnpj: str = "12345678000195") -> Path:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "BR"),
            x509.NameAttribute(NameOID.STATE_OR_PROVINCE_NAME, "Minas Gerais"),
            x509.NameAttribute(NameOID.LOCALITY_NAME, "Belo Horizonte"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Empresa Teste LTDA"),
            x509.NameAttribute(NameOID.COMMON_NAME, "Empresa Teste LTDA"),
            x509.NameAttribute(NameOID.SERIAL_NUMBER, owner_cnpj),
        ]
    )

    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(private_key, hashes.SHA256())
    )

    pfx_blob = pkcs12.serialize_key_and_certificates(
        name=b"empresa-teste",
        key=private_key,
        cert=certificate,
        cas=None,
        encryption_algorithm=serialization.BestAvailableEncryption(password.encode("utf-8")),
    )

    pfx_path = tmp_path / "empresa_teste.pfx"
    pfx_path.write_bytes(pfx_blob)
    return pfx_path


def test_cert_handler_validates_pkcs12_bundle(tmp_path):
    password = "senha-segura"
    pfx_path = _create_test_pfx(tmp_path, password)

    handler = CertificateHandler(cert_file=str(pfx_path), cert_password=password, runtime_cert_dir=tmp_path / "runtime")
    result = handler.validate()

    assert result["ok"] is True
    assert result["status"] in {"valid", "expiring_soon"}
    assert result["subject_cnpj"] == "12345678000195"
    assert result["valid_to"] is not None


def test_cert_handler_rejects_wrong_password(tmp_path):
    pfx_path = _create_test_pfx(tmp_path, "senha-correta")

    handler = CertificateHandler(cert_file=str(pfx_path), cert_password="senha-errada", runtime_cert_dir=tmp_path / "runtime")
    result = handler.validate()

    assert result["ok"] is False
    assert result["status"] == "invalid_password"
    assert "Senha do certificado incorreta" in result["message"]


def test_runtime_certificate_files_are_created_and_absolute(tmp_path):
    password = "senha-segura"
    pfx_path = _create_test_pfx(tmp_path, password)
    runtime_dir = tmp_path / "runtime_certs"
    handler = CertificateHandler(cert_file=str(pfx_path), cert_password=password, runtime_cert_dir=runtime_dir)

    state = handler.prepare_runtime_certificate_files()
    cert_path, key_path = handler.get_requests_cert_tuple()

    assert state["valid"] is True
    assert Path(cert_path).is_absolute()
    assert Path(key_path).is_absolute()
    assert Path(cert_path).exists()
    assert Path(key_path).exists()
    assert runtime_dir.exists()


def test_missing_runtime_files_trigger_automatic_rebuild(tmp_path):
    password = "senha-segura"
    pfx_path = _create_test_pfx(tmp_path, password)
    runtime_dir = tmp_path / "runtime_certs"
    handler = CertificateHandler(cert_file=str(pfx_path), cert_password=password, runtime_cert_dir=runtime_dir)

    handler.prepare_runtime_certificate_files()
    cert_path = runtime_dir / "client_cert.pem"
    key_path = runtime_dir / "client_key.pem"
    cert_path.unlink()
    key_path.unlink()

    state = handler.validate_runtime_certificate_files(rebuild_if_missing=True)

    assert state["valid"] is True
    assert state["rebuilt"] is True
    assert cert_path.exists()
    assert key_path.exists()


def test_runtime_certificate_rebuilds_when_source_pfx_changes(tmp_path):
    password = "senha-segura"
    pfx_path = _create_test_pfx(tmp_path, password, owner_cnpj="12345678000195")
    runtime_dir = tmp_path / "runtime_certs"
    handler = CertificateHandler(cert_file=str(pfx_path), cert_password=password, runtime_cert_dir=runtime_dir)

    first_state = handler.prepare_runtime_certificate_files()
    cert_path = runtime_dir / "client_cert.pem"
    first_cert_blob = cert_path.read_bytes()

    time.sleep(0.01)
    _create_test_pfx(tmp_path, password, owner_cnpj="87654321000100")
    state = handler.validate_runtime_certificate_files(rebuild_if_missing=True)

    assert state["valid"] is True
    assert state["rebuilt"] is True
    assert state["source_matches"] is True
    assert state["source_signature"] != first_state["source_signature"]
    assert cert_path.read_bytes() != first_cert_blob
    assert handler.validate()["subject_cnpj"] == "87654321000100"


def test_existing_runtime_files_are_invalid_when_source_pfx_is_missing(tmp_path):
    password = "senha-segura"
    pfx_path = _create_test_pfx(tmp_path, password)
    runtime_dir = tmp_path / "runtime_certs"
    handler = CertificateHandler(cert_file=str(pfx_path), cert_password=password, runtime_cert_dir=runtime_dir)

    handler.prepare_runtime_certificate_files()
    pfx_path.unlink()

    state = handler.validate_runtime_certificate_files(rebuild_if_missing=False)

    assert state["valid"] is False
    assert state["cert_exists"] is True
    assert state["key_exists"] is True
    assert state["source_matches"] is False
    assert "source_error" in state


def test_structured_ssl_error_is_raised_when_runtime_files_cannot_be_recreated(tmp_path, monkeypatch):
    password = "senha-segura"
    pfx_path = _create_test_pfx(tmp_path, password)
    handler = CertificateHandler(cert_file=str(pfx_path), cert_password=password, runtime_cert_dir=tmp_path / "runtime_certs")
    client = NfseClient(use_mock=False)
    client.cert_handler = handler
    client.api_base_url = "https://example.test"

    def _raise_runtime_error():
        raise RuntimeError("Os arquivos runtime do certificado nao puderam ser preparados para a conexao mTLS.")

    monkeypatch.setattr(handler, "get_requests_cert_tuple", _raise_runtime_error)

    with pytest.raises(NfseSslError) as exc_info:
        client._get_dfe_by_nsu_sync(123)

    assert exc_info.value.error_code == "SSL_ERROR"
    assert "mTLS" in str(exc_info.value)
    assert exc_info.value.details["operation"] == "consulta_dfe_por_nsu"
    assert "runtime_cert_dir" in exc_info.value.details


def test_active_certificate_path_does_not_use_named_temporary_file():
    source = (Path(__file__).resolve().parents[1] / "app" / "cert_handler.py").read_text(encoding="utf-8")
    assert "NamedTemporaryFile" not in source
    assert "TemporaryDirectory" not in source
    assert "tempfile" not in source

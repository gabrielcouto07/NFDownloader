"""
Tests for PKCS#12 certificate handling.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

from app.cert_handler import CertificateHandler


def _create_test_pfx(tmp_path: Path, password: str) -> Path:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "BR"),
            x509.NameAttribute(NameOID.STATE_OR_PROVINCE_NAME, "Minas Gerais"),
            x509.NameAttribute(NameOID.LOCALITY_NAME, "Belo Horizonte"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Empresa Teste LTDA"),
            x509.NameAttribute(NameOID.COMMON_NAME, "Empresa Teste LTDA"),
            x509.NameAttribute(NameOID.SERIAL_NUMBER, "12345678000195"),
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

    handler = CertificateHandler(cert_file=str(pfx_path), cert_password=password)
    result = handler.validate()

    assert result["ok"] is True
    assert result["status"] in {"valid", "expiring_soon"}
    assert result["subject_cnpj"] == "12345678000195"
    assert result["valid_to"] is not None


def test_cert_handler_rejects_wrong_password(tmp_path):
    pfx_path = _create_test_pfx(tmp_path, "senha-correta")

    handler = CertificateHandler(cert_file=str(pfx_path), cert_password="senha-errada")
    result = handler.validate()

    assert result["ok"] is False
    assert result["status"] == "invalid_password"
    assert "Senha do certificado incorreta" in result["message"]


def test_cert_handler_provides_temp_cert_tuple(tmp_path):
    password = "senha-segura"
    pfx_path = _create_test_pfx(tmp_path, password)
    handler = CertificateHandler(cert_file=str(pfx_path), cert_password=password)

    with handler.temporary_cert_tuple() as cert_tuple:
        cert_path = Path(cert_tuple[0])
        key_path = Path(cert_tuple[1])
        assert cert_path.exists()
        assert key_path.exists()

    assert not cert_path.exists()
    assert not key_path.exists()

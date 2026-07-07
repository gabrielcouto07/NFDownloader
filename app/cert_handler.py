"""
Certificate handling for SEFAZ mutual TLS requests.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import re
import tempfile
from typing import Any, Iterator, Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import pkcs12

from app.config import settings
from app.utils import logger


class CertificateHandler:
    """Load, validate and temporarily export an A1 certificate."""

    def __init__(self, config=None, cert_file: str | None = None, cert_password: str | None = None):
        self.config = config or settings
        cert_value = self.config.cert_file if cert_file is None else cert_file
        password_value = self.config.cert_password if cert_password is None else cert_password

        self.cert_file = str(self.config.resolve_path(cert_value)) if cert_value else ""
        self.cert_password = password_value or ""

        self._private_key = None
        self._certificate = None
        self._ca_certs = []
        self._temp_cert_path: Optional[Path] = None
        self._temp_key_path: Optional[Path] = None

    def validate(self) -> dict[str, Any]:
        """Validate file presence, password and expiration."""
        if not self.cert_file:
            return self._validation_result(
                ok=False,
                status="not_configured",
                message="Caminho do certificado nao configurado",
            )

        cert_path = Path(self.cert_file)
        if not cert_path.exists():
            return self._validation_result(
                ok=False,
                status="file_not_found",
                message=f"Arquivo de certificado nao encontrado: {cert_path}",
            )

        if cert_path.suffix.lower() not in (".pfx", ".p12"):
            return self._validation_result(
                ok=False,
                status="invalid_format",
                message=f"Formato de certificado invalido: {cert_path.suffix}. Use .pfx ou .p12",
            )

        if not self.cert_password:
            return self._validation_result(
                ok=False,
                status="not_configured",
                message="Senha do certificado nao configurada",
            )

        try:
            self._load_certificate()
        except ValueError:
            return self._validation_result(
                ok=False,
                status="invalid_password",
                message="Senha do certificado incorreta ou arquivo PKCS#12 corrompido",
            )
        except Exception as exc:
            return self._validation_result(
                ok=False,
                status="invalid_format",
                message=f"Erro ao carregar certificado: {exc}",
            )

        info = self.get_certificate_info()
        if not info:
            return self._validation_result(
                ok=False,
                status="invalid_format",
                message="Nao foi possivel ler os metadados do certificado",
            )

        expires_at = info["valid_to"]
        expires_in_days = info["expires_in_days"]
        if not info["is_valid_now"]:
            return self._validation_result(
                ok=False,
                status="expired",
                message="Certificado expirado",
                info=info,
            )

        status = "expiring_soon" if expires_in_days is not None and expires_in_days <= 30 else "valid"
        message = "Certificado valido" if status == "valid" else "Certificado valido, mas proximo do vencimento"
        return self._validation_result(ok=True, status=status, message=message, info=info)

    def get_certificate_info(self) -> dict[str, Any]:
        """Return certificate metadata if available."""
        try:
            self._load_certificate()
        except Exception as exc:
            logger.error("Erro ao extrair informacoes do certificado: %s", exc)
            return {}

        if not self._certificate:
            return {}

        valid_from = self._certificate_valid_from()
        valid_to = self._certificate_valid_to()
        now = datetime.now(timezone.utc)
        subject_map = self._name_to_dict(self._certificate.subject)
        issuer_map = self._name_to_dict(self._certificate.issuer)
        owner_cnpj = self._extract_owner_cnpj(subject_map)

        return {
            "subject": subject_map,
            "issuer": issuer_map,
            "subject_string": self._certificate.subject.rfc4514_string(),
            "issuer_string": self._certificate.issuer.rfc4514_string(),
            "serial_number": str(self._certificate.serial_number),
            "valid_from": valid_from,
            "valid_to": valid_to,
            "is_valid_now": valid_from <= now <= valid_to,
            "expires_in_days": (valid_to - now).days,
            "owner_name": subject_map.get("commonName") or subject_map.get("organizationName"),
            "owner_cnpj": owner_cnpj,
        }

    def prepare_for_request(self) -> bool:
        """Prepare temporary PEM files for requests/httpx usage."""
        validation = self.validate()
        if not validation["ok"]:
            logger.error("Certificado invalido para requisicao: %s", validation["message"])
            return False

        try:
            self._write_temp_pem_files()
            return True
        except Exception as exc:
            logger.error("Erro ao preparar arquivos temporarios do certificado: %s", exc, exc_info=True)
            self.cleanup()
            return False

    def get_cert_tuple(self) -> tuple[str, str]:
        """Return the `(cert_path, key_path)` tuple expected by requests."""
        if not self.prepare_for_request():
            raise RuntimeError("Nao foi possivel preparar certificado para requisicao")

        if not self._temp_cert_path or not self._temp_key_path:
            raise RuntimeError("Arquivos temporarios do certificado nao foram criados")

        return str(self._temp_cert_path), str(self._temp_key_path)

    @contextmanager
    def temporary_cert_tuple(self) -> Iterator[tuple[str, str]]:
        """Yield a temporary cert tuple and guarantee cleanup afterwards."""
        cert_tuple = self.get_cert_tuple()
        try:
            yield cert_tuple
        finally:
            self.cleanup()

    def get_request_params(self) -> dict[str, Any]:
        """Return a requests-compatible parameter set."""
        cert_path, key_path = self.get_cert_tuple()
        return {
            "cert": (cert_path, key_path),
            "verify": True,
            "timeout": 30,
        }

    def cleanup(self) -> None:
        """Delete temporary PEM files if they exist."""
        for temp_path_attr in ("_temp_cert_path", "_temp_key_path"):
            temp_path = getattr(self, temp_path_attr)
            if temp_path:
                try:
                    Path(temp_path).unlink(missing_ok=True)
                except Exception as exc:
                    logger.warning("Erro ao remover arquivo temporario de certificado: %s", exc)
                finally:
                    setattr(self, temp_path_attr, None)

    def health_payload(self) -> dict[str, Any]:
        """Return a compact certificate diagnostic payload for `/health`."""
        validation = self.validate()
        cert_expires = None
        if validation.get("valid_to"):
            cert_expires = validation["valid_to"].date().isoformat()

        mapped_status = validation["status"]
        if mapped_status in {"file_not_found", "invalid_password", "invalid_format"}:
            mapped_status = "not_configured"

        return {
            "cert_status": mapped_status,
            "cert_expires": cert_expires,
            "cert_message": validation["message"],
            "cert_subject_cnpj": validation.get("subject_cnpj"),
        }

    def _load_certificate(self) -> None:
        """Load the PKCS#12 bundle into memory once."""
        if self._certificate is not None and self._private_key is not None:
            return

        cert_path = Path(self.cert_file)
        with cert_path.open("rb") as cert_file:
            bundle = cert_file.read()

        private_key, certificate, additional_certs = pkcs12.load_key_and_certificates(
            bundle,
            self.cert_password.encode("utf-8"),
        )

        if private_key is None or certificate is None:
            raise ValueError("PKCS#12 sem chave privada ou certificado publico")

        self._private_key = private_key
        self._certificate = certificate
        self._ca_certs = list(additional_certs or [])

    def _write_temp_pem_files(self) -> None:
        """Write temporary PEM files for the current bundle."""
        self._load_certificate()
        self.cleanup()

        cert_blob = self._certificate.public_bytes(serialization.Encoding.PEM)
        for ca_cert in self._ca_certs:
            cert_blob += ca_cert.public_bytes(serialization.Encoding.PEM)

        key_blob = self._private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )

        cert_handle = tempfile.NamedTemporaryFile(mode="wb", suffix=".pem", delete=False)
        key_handle = tempfile.NamedTemporaryFile(mode="wb", suffix=".pem", delete=False)

        try:
            cert_handle.write(cert_blob)
            key_handle.write(key_blob)
            cert_handle.flush()
            key_handle.flush()
        finally:
            cert_handle.close()
            key_handle.close()

        self._temp_cert_path = Path(cert_handle.name)
        self._temp_key_path = Path(key_handle.name)

    def _validation_result(
        self,
        *,
        ok: bool,
        status: str,
        message: str,
        info: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        info = info or {}
        payload = {
            "ok": ok,
            "status": status,
            "message": message,
            "subject_cnpj": info.get("owner_cnpj"),
            "subject_name": info.get("owner_name"),
            "valid_from": info.get("valid_from"),
            "valid_to": info.get("valid_to"),
            "expires_in_days": info.get("expires_in_days"),
        }
        log_level = logger.info if ok else logger.warning
        log_level("Status do certificado: %s - %s", status, message)
        return payload

    @staticmethod
    def _name_to_dict(name) -> dict[str, str]:
        values: dict[str, str] = {}
        for attribute in name:
            key = getattr(attribute.oid, "_name", None) or attribute.oid.dotted_string
            values[key] = attribute.value
        return values

    @staticmethod
    def _extract_owner_cnpj(subject_map: dict[str, str]) -> Optional[str]:
        searchable_values = " ".join(str(value) for value in subject_map.values() if value)
        match = re.search(r"(\d{14})", searchable_values)
        if match:
            return match.group(1)
        return None

    def _certificate_valid_from(self) -> datetime:
        candidate = getattr(self._certificate, "not_valid_before_utc", None)
        if candidate is not None:
            return candidate
        return self._certificate.not_valid_before.replace(tzinfo=timezone.utc)

    def _certificate_valid_to(self) -> datetime:
        candidate = getattr(self._certificate, "not_valid_after_utc", None)
        if candidate is not None:
            return candidate
        return self._certificate.not_valid_after.replace(tzinfo=timezone.utc)

    def __del__(self) -> None:
        self.cleanup()


certificate_handler = CertificateHandler()

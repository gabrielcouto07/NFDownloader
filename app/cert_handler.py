"""
Certificate handling for SEFAZ mutual TLS requests.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Iterator, Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import pkcs12

from app.config import settings
from app.utils import logger


class RuntimeCertificateManager:
    """Prepare and validate stable runtime certificate files for requests."""

    def __init__(self, handler: "CertificateHandler", runtime_cert_dir: str | Path | None = None) -> None:
        self.handler = handler
        if runtime_cert_dir is not None:
            self.runtime_dir = Path(runtime_cert_dir).resolve()
        else:
            self.runtime_dir = handler.config.get_runtime_certificates_dir().resolve()

        self.cert_path = (self.runtime_dir / "client_cert.pem").resolve()
        self.key_path = (self.runtime_dir / "client_key.pem").resolve()
        self.chain_path = (self.runtime_dir / "client_chain.pem").resolve()
        self.metadata_path = (self.runtime_dir / "client_meta.json").resolve()

    def prepare_runtime_certificate_files(self, *, force: bool = False) -> dict[str, Any]:
        """Materialize deterministic PEM files for the lifetime of the process."""
        validation = self.handler.validate()
        if not validation["ok"]:
            state = self.runtime_state()
            state.update(
                {
                    "valid": False,
                    "prepared": False,
                    "reused": False,
                    "prepare_error": validation["message"],
                }
            )
            logger.warning(
                "Nao foi possivel preparar arquivos runtime do certificado. runtime_dir=%s motivo=%s",
                self.runtime_dir,
                validation["message"],
            )
            return state

        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        source_signature = self._source_signature()
        metadata = self._read_metadata()
        current_state = self.runtime_state()
        current_valid = (
            current_state["cert_exists"]
            and current_state["key_exists"]
            and current_state["cert_readable"]
            and current_state["key_readable"]
        )

        if not force and current_valid and metadata.get("source_signature") == source_signature:
            logger.info(
                "Arquivos runtime do certificado reutilizados. runtime_dir=%s cert=%s key=%s",
                self.runtime_dir,
                self.cert_path,
                self.key_path,
            )
            current_state.update(
                {
                    "valid": True,
                    "prepared": True,
                    "reused": True,
                    "source_signature": source_signature,
                }
            )
            return current_state

        self.handler._load_certificate()
        cert_blob = self.handler._certificate.public_bytes(serialization.Encoding.PEM)
        chain_blob = b"".join(ca_cert.public_bytes(serialization.Encoding.PEM) for ca_cert in self.handler._ca_certs)
        cert_bundle_blob = cert_blob + chain_blob
        key_blob = self.handler._private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )

        self.cert_path.write_bytes(cert_bundle_blob)
        self.key_path.write_bytes(key_blob)
        if chain_blob:
            self.chain_path.write_bytes(chain_blob)
        elif self.chain_path.exists():
            self.chain_path.unlink()

        self.metadata_path.write_text(
            json.dumps(
                {
                    "prepared_at": datetime.now(timezone.utc).isoformat(),
                    "runtime_dir": str(self.runtime_dir),
                    "cert_path": str(self.cert_path),
                    "key_path": str(self.key_path),
                    "chain_path": str(self.chain_path),
                    "source_cert_file": self.handler.cert_file,
                    "source_signature": source_signature,
                },
                ensure_ascii=True,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        logger.info(
            "Arquivos runtime do certificado criados. runtime_dir=%s cert=%s key=%s chain=%s",
            self.runtime_dir,
            self.cert_path,
            self.key_path,
            self.chain_path if self.chain_path.exists() else "nao_aplicavel",
        )

        state = self.runtime_state()
        state.update(
            {
                "valid": True,
                "prepared": True,
                "reused": False,
                "source_signature": source_signature,
            }
        )
        return state

    def validate_runtime_certificate_files(self, *, rebuild_if_missing: bool = True) -> dict[str, Any]:
        """Validate that runtime certificate files exist and are readable."""
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        state = self.runtime_state()
        files_valid = (
            state["cert_exists"]
            and state["key_exists"]
            and state["cert_readable"]
            and state["key_readable"]
        )
        if files_valid:
            source_signature, source_error = self._current_source_signature()
            state["source_matches"] = bool(source_signature and state.get("source_signature") == source_signature)
            if source_signature:
                state["current_source_signature"] = source_signature
            if source_error:
                state["valid"] = False
                state["source_error"] = source_error
                logger.warning(
                    "Arquivos runtime do certificado existem, mas o PFX configurado nao esta disponivel. "
                    "runtime_dir=%s cert_file=%s erro=%s",
                    self.runtime_dir,
                    self.handler.cert_file,
                    source_error,
                )
                return state
            if state["source_matches"]:
                logger.info(
                    "Arquivos runtime do certificado validados. cert=%s key=%s",
                    self.cert_path,
                    self.key_path,
                )
                state["valid"] = True
                return state

            logger.warning(
                "Arquivos runtime do certificado estao desatualizados. runtime_dir=%s cert_file=%s rebuild_if_missing=%s",
                self.runtime_dir,
                self.handler.cert_file,
                rebuild_if_missing,
            )
            if rebuild_if_missing:
                self.prepare_runtime_certificate_files(force=True)
                state = self.runtime_state()
                rebuilt_valid = (
                    state["cert_exists"]
                    and state["key_exists"]
                    and state["cert_readable"]
                    and state["key_readable"]
                    and state.get("source_signature") == source_signature
                )
                state["source_matches"] = rebuilt_valid
                state["current_source_signature"] = source_signature
                if rebuilt_valid:
                    logger.info(
                        "Arquivos runtime do certificado reconstruidos apos troca do PFX. cert=%s key=%s",
                        self.cert_path,
                        self.key_path,
                    )
                    state["valid"] = True
                    state["rebuilt"] = True
                    return state

            state["valid"] = False
            return state

        logger.warning(
            "Falha na validacao dos arquivos runtime do certificado. runtime_dir=%s cert=%s exists(cert)=%s key=%s exists(key)=%s rebuild_if_missing=%s",
            self.runtime_dir,
            self.cert_path,
            state["cert_exists"],
            self.key_path,
            state["key_exists"],
            rebuild_if_missing,
        )
        if rebuild_if_missing:
            logger.warning(
                "Tentando reconstruir arquivos runtime do certificado. runtime_dir=%s",
                self.runtime_dir,
            )
            self.prepare_runtime_certificate_files(force=True)
            state = self.runtime_state()
            valid = (
                state["cert_exists"]
                and state["key_exists"]
                and state["cert_readable"]
                and state["key_readable"]
            )
            if valid:
                logger.info(
                    "Arquivos runtime do certificado reconstruidos com sucesso. cert=%s key=%s",
                    self.cert_path,
                    self.key_path,
                )
                state["valid"] = True
                state["rebuilt"] = True
                return state

        state["valid"] = False
        return state

    def get_requests_cert_tuple(self) -> tuple[str, str]:
        """Return a stable absolute `(cert_path, key_path)` tuple for requests."""
        state = self.validate_runtime_certificate_files(rebuild_if_missing=True)
        if not state["valid"]:
            raise RuntimeError("Os arquivos runtime do certificado nao puderam ser preparados para a conexao mTLS.")

        logger.info(
            "Usando arquivos runtime do certificado. runtime_dir=%s cert_path=%s key_path=%s",
            self.runtime_dir,
            self.cert_path,
            self.key_path,
        )
        return str(self.cert_path), str(self.key_path)

    def cleanup_runtime_certificate_files(self) -> None:
        """Remove managed runtime certificate files, when explicitly requested."""
        for path in (self.cert_path, self.key_path, self.chain_path, self.metadata_path):
            try:
                path.unlink(missing_ok=True)
            except Exception as exc:
                logger.warning("Erro ao remover arquivo runtime do certificado %s: %s", path, exc)

    def runtime_state(self) -> dict[str, Any]:
        """Return non-secret runtime file metadata for health/debug visibility."""
        metadata = self._read_metadata()
        return {
            "runtime_dir": str(self.runtime_dir),
            "cert_path": str(self.cert_path),
            "key_path": str(self.key_path),
            "chain_path": str(self.chain_path),
            "metadata_path": str(self.metadata_path),
            "cert_exists": self.cert_path.exists(),
            "key_exists": self.key_path.exists(),
            "chain_exists": self.chain_path.exists(),
            "metadata_exists": self.metadata_path.exists(),
            "cert_readable": self._is_readable(self.cert_path),
            "key_readable": self._is_readable(self.key_path),
            "chain_readable": self._is_readable(self.chain_path),
            "prepared_in_process": bool(metadata),
            "source_signature": metadata.get("source_signature"),
        }

    def _read_metadata(self) -> dict[str, Any]:
        if not self.metadata_path.exists():
            return {}
        try:
            return json.loads(self.metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Nao foi possivel ler metadados runtime do certificado: %s", exc)
            return {}

    def _source_signature(self) -> str:
        cert_path = Path(self.handler.cert_file)
        stat = cert_path.stat()
        return f"{cert_path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}"

    def _current_source_signature(self) -> tuple[str | None, str | None]:
        try:
            return self._source_signature(), None
        except OSError as exc:
            return None, str(exc)

    @staticmethod
    def _is_readable(path: Path) -> bool:
        if not path.exists() or not path.is_file():
            return False
        try:
            with path.open("rb") as handle:
                handle.read(1)
            return True
        except OSError:
            return False


class CertificateHandler:
    """Load, validate and export an A1 certificate to stable runtime files."""

    def __init__(
        self,
        config=None,
        cert_file: str | None = None,
        cert_password: str | None = None,
        runtime_cert_dir: str | Path | None = None,
    ):
        self.config = config or settings
        cert_value = self.config.cert_file if cert_file is None else cert_file
        password_value = self.config.cert_password if cert_password is None else cert_password

        self.cert_file = str(self.config.resolve_path(cert_value)) if cert_value else ""
        self.cert_password = password_value or ""

        self._private_key = None
        self._certificate = None
        self._ca_certs = []
        self._loaded_source_signature = None
        self._runtime_manager = RuntimeCertificateManager(self, runtime_cert_dir=runtime_cert_dir)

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
        """Prepare stable runtime PEM files for requests/httpx usage."""
        state = self.prepare_runtime_certificate_files()
        return bool(state.get("valid"))

    def prepare_runtime_certificate_files(self, *, force: bool = False) -> dict[str, Any]:
        """Prepare stable runtime certificate files."""
        return self._runtime_manager.prepare_runtime_certificate_files(force=force)

    def validate_runtime_certificate_files(self, *, rebuild_if_missing: bool = True) -> dict[str, Any]:
        """Validate the stable runtime certificate files."""
        return self._runtime_manager.validate_runtime_certificate_files(rebuild_if_missing=rebuild_if_missing)

    def get_requests_cert_tuple(self) -> tuple[str, str]:
        """Return the stable `(cert_path, key_path)` tuple expected by requests."""
        return self._runtime_manager.get_requests_cert_tuple()

    def get_cert_tuple(self) -> tuple[str, str]:
        """Backward-compatible alias used by the requests integration."""
        return self.get_requests_cert_tuple()

    @contextmanager
    def temporary_cert_tuple(self) -> Iterator[tuple[str, str]]:
        """Yield a stable cert tuple without deleting files after the request."""
        yield self.get_requests_cert_tuple()

    def get_request_params(self) -> dict[str, Any]:
        """Return a requests-compatible parameter set."""
        cert_path, key_path = self.get_requests_cert_tuple()
        return {
            "cert": (cert_path, key_path),
            "verify": True,
            "timeout": 30,
        }

    def cleanup_runtime_certificate_files(self) -> None:
        """Explicitly remove runtime certificate files."""
        self._runtime_manager.cleanup_runtime_certificate_files()

    def cleanup(self) -> None:
        """Backward-compatible explicit cleanup alias."""
        self.cleanup_runtime_certificate_files()

    def health_payload(self) -> dict[str, Any]:
        """Return a compact certificate diagnostic payload for `/health`."""
        validation = self.validate()
        cert_expires = None
        if validation.get("valid_to"):
            cert_expires = validation["valid_to"].date().isoformat()

        mapped_status = validation["status"]
        if mapped_status in {"file_not_found", "invalid_password", "invalid_format"}:
            mapped_status = "not_configured"

        runtime_state = self.validate_runtime_certificate_files(rebuild_if_missing=False)
        return {
            "cert_status": mapped_status,
            "cert_expires": cert_expires,
            "cert_message": validation["message"],
            "cert_subject_cnpj": validation.get("subject_cnpj"),
            "cert_runtime_dir": runtime_state["runtime_dir"],
            "cert_runtime_prepared": runtime_state["valid"],
            "cert_runtime_cert_path": runtime_state["cert_path"],
            "cert_runtime_key_path": runtime_state["key_path"],
            "cert_runtime_chain_path": runtime_state["chain_path"],
            "cert_runtime_cert_exists": runtime_state["cert_exists"],
            "cert_runtime_key_exists": runtime_state["key_exists"],
            "cert_runtime_chain_exists": runtime_state["chain_exists"],
            "cert_runtime_cert_readable": runtime_state["cert_readable"],
            "cert_runtime_key_readable": runtime_state["key_readable"],
            "cert_runtime_chain_readable": runtime_state["chain_readable"],
            "cert_runtime_metadata_exists": runtime_state["metadata_exists"],
        }

    def _load_certificate(self) -> None:
        """Load the PKCS#12 bundle into memory once."""
        source_signature = self._source_signature()
        if (
            self._certificate is not None
            and self._private_key is not None
            and self._loaded_source_signature == source_signature
        ):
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
        self._loaded_source_signature = source_signature

    def _source_signature(self) -> str:
        cert_path = Path(self.cert_file)
        stat = cert_path.stat()
        return f"{cert_path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}"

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


certificate_handler = CertificateHandler()

"""Dedicated storage helpers for the operational NFS-e downloader."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
from pathlib import Path
import shutil
from typing import TYPE_CHECKING, Any, Optional

from app.config import settings
from app.services.pdf_service import validate_pdf_bytes, validate_pdf_file
from app.utils import build_file_name, file_already_exists_on_disk, logger, sanitize_filename

if TYPE_CHECKING:
    from app.clients.nfse_client import NfseRemoteDocument


@dataclass
class SaveOutcome:
    """Describe the final result of a single file write attempt."""

    status: str
    path: Path
    content_hash: str
    size_bytes: int
    message: str

    @property
    def saved(self) -> bool:
        return self.status == "saved"

    @property
    def already_exists(self) -> bool:
        return self.status == "already_exists"


class StorageService:
    """Persist XML/PDF files in the clean NFSE-only shared structure."""

    NFSE_STATUSES = ("EMITIDAS", "RECEBIDAS")
    NFSE_FILE_TYPES = ("XML", "PDF")
    LEGACY_FAMILY_ROOTS = ("NFE", "CTE", "MDFE")

    def __init__(self, root_path: str | Path | None = None) -> None:
        self.base_dir, self.root_path, runtime_dir = self._resolve_paths(root_path)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.root_path.mkdir(parents=True, exist_ok=True)

        self.logs_dir = self.base_dir / "logs"
        self.exports_dir = self.base_dir / ".exports"
        self.network_quarantine_dir = self.base_dir / ".quarantine"
        self.shared_runtime_dir = self.base_dir / ".runtime"
        self.runtime_certificates_dir = self.shared_runtime_dir / "certificates"
        self.runtime_dir = runtime_dir
        self.cache_dir = self.runtime_dir / "cache"
        self.quarantine_dir = self.runtime_dir / "quarantine"

        for path in (
            self.logs_dir,
            self.exports_dir,
            self.network_quarantine_dir,
            self.shared_runtime_dir,
            self.runtime_certificates_dir,
            self.runtime_dir,
            self.cache_dir,
            self.quarantine_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

        self.collision_policy = str(getattr(settings, "nfse_collision_policy", "skip") or "skip").strip().lower()
        if self.collision_policy not in {"skip", "overwrite", "suffix"}:
            self.collision_policy = "skip"

        self.ensure_base_structure()

    def get_root_path(self) -> Path:
        """Return the shared NFS-e root."""
        return self.root_path

    @staticmethod
    def _resolve_paths(root_path: str | Path | None) -> tuple[Path, Path, Path]:
        if root_path is None:
            return (
                settings.get_storage_base_path(),
                settings.get_nfse_root_path(),
                settings.get_nfse_runtime_dir(),
            )

        candidate = settings.resolve_path(str(root_path))
        if candidate.name.upper() == "NFSE":
            base_dir = candidate.parent
            nfse_root = candidate
        else:
            base_dir = candidate
            nfse_root = base_dir / "NFSE"

        runtime_dir = (base_dir / ".runtime").resolve()
        return base_dir, nfse_root, runtime_dir

    def _required_directories(self) -> list[Path]:
        return [
            self.logs_dir,
            self.exports_dir,
            self.network_quarantine_dir,
            self.root_path / "EMITIDAS" / "XML",
            self.root_path / "EMITIDAS" / "PDF",
            self.root_path / "RECEBIDAS" / "XML",
            self.root_path / "RECEBIDAS" / "PDF",
        ]

    def ensure_nfse_clean_structure(self, base_dir: str | Path | None = None) -> dict[str, Any]:
        """Create and verify the deterministic NFSE directory structure."""
        if base_dir is not None:
            service = StorageService(base_dir)
            return service.ensure_nfse_clean_structure()

        created: list[str] = []
        verified: list[str] = []
        missing_after_check: list[str] = []

        for path in self._required_directories():
            existed_before = path.exists()
            path.mkdir(parents=True, exist_ok=True)
            if existed_before:
                verified.append(str(path))
            else:
                created.append(str(path))
            if not path.exists():
                missing_after_check.append(str(path))

        payload = {
            "base_dir": str(self.base_dir),
            "created": created,
            "verified": verified,
            "missing_after_check": missing_after_check,
            "ok": not missing_after_check,
        }

        logger.info(
            "Estrutura NFSE verificada. base_dir=%s created=%s verified=%s ok=%s",
            self.base_dir,
            len(created),
            len(verified),
            payload["ok"],
        )
        return payload

    def ensure_base_structure(self) -> None:
        """Create the required clean NFSE structure."""
        result = self.ensure_nfse_clean_structure()
        if not result["ok"]:
            missing = ", ".join(result["missing_after_check"])
            raise RuntimeError(f"Falha ao criar a estrutura NFSE limpa: {missing}")

    def audit_nfse_structure(self, base_dir: str | Path | None = None) -> dict[str, Any]:
        """Inspect the storage root and report whether the NFSE structure is clean."""
        if base_dir is not None:
            service = StorageService(base_dir)
            return service.audit_nfse_structure()

        expected_folders = self._required_directories()
        expected_root = {
            self.logs_dir.resolve(),
            self.exports_dir.resolve(),
            self.network_quarantine_dir.resolve(),
            self.root_path.resolve(),
            (self.root_path / "EMITIDAS").resolve(),
            (self.root_path / "RECEBIDAS").resolve(),
            (self.root_path / "EMITIDAS" / "XML").resolve(),
            (self.root_path / "EMITIDAS" / "PDF").resolve(),
            (self.root_path / "RECEBIDAS" / "XML").resolve(),
            (self.root_path / "RECEBIDAS" / "PDF").resolve(),
        }

        unexpected_folders: list[str] = []
        misplaced_files: list[str] = []
        final_file_dirs = {
            (self.root_path / "EMITIDAS" / "XML").resolve(),
            (self.root_path / "EMITIDAS" / "PDF").resolve(),
            (self.root_path / "RECEBIDAS" / "XML").resolve(),
            (self.root_path / "RECEBIDAS" / "PDF").resolve(),
        }

        if self.base_dir.exists():
            for path in self.base_dir.rglob("*"):
                resolved = path.resolve()
                if path.is_dir():
                    if resolved in expected_root:
                        continue
                    if self._is_inside_allowed_support_folder(path):
                        continue
                    unexpected_folders.append(str(path))
                elif path.is_file():
                    if path.parent.resolve() in final_file_dirs:
                        continue
                    if self._is_inside_allowed_support_folder(path):
                        continue
                    misplaced_files.append(str(path))

        clean = not unexpected_folders and not misplaced_files and all(path.exists() for path in expected_folders)
        payload = {
            "base_dir": str(self.base_dir),
            "expected_folders": [{"path": str(path), "exists": path.exists()} for path in expected_folders],
            "unexpected_folders": sorted(unexpected_folders),
            "misplaced_files": sorted(misplaced_files),
            "clean": clean,
            "ok": clean,
        }
        logger.info(
            "Auditoria NFSE concluida. base_dir=%s clean=%s unexpected=%s misplaced=%s",
            self.base_dir,
            clean,
            len(unexpected_folders),
            len(misplaced_files),
        )
        return payload

    def audit_structure(self) -> dict[str, Any]:
        """Backward-compatible alias for NFSE storage audit."""
        return self.audit_nfse_structure()

    def rebuild_clean_structure(self) -> dict[str, Any]:
        """Ensure the final structure exists without attempting legacy migrations."""
        result = self.ensure_nfse_clean_structure()
        audit = self.audit_nfse_structure()
        return {
            "created": result["created"],
            "verified": result["verified"],
            "errors": result["missing_after_check"],
            "clean": audit["clean"],
        }

    def rebuild_nfse_structure(self) -> Path:
        """Delete and recreate only the clean NFSE tree."""
        nfse_root = self.root_path.resolve()
        base_root = self.base_dir.resolve()

        if nfse_root == base_root or base_root not in nfse_root.parents:
            raise ValueError(f"Caminho NFSE inseguro para limpeza: {nfse_root}")

        if nfse_root.exists():
            shutil.rmtree(nfse_root)
            logger.warning("Estrutura NFSE anterior removida para recriacao limpa: %s", nfse_root)

        self.ensure_base_structure()
        logger.info("Estrutura NFSE limpa recriada em %s", nfse_root)
        return nfse_root

    def resolve_document_directory(
        self,
        document_family: str,
        file_format: str,
        status: str,
        reference_date: datetime | None = None,
    ) -> Path:
        """Resolve the target directory from family, format and status."""
        family = (document_family or "NFSE").upper()
        file_type = (file_format or "XML").upper()
        normalized_status = (status or "recebida").strip().lower()

        if family == "NFSE":
            branch = "RECEBIDAS" if normalized_status in {"recebida", "recebido"} else "EMITIDAS"
            path = self.root_path / branch / file_type
            path.mkdir(parents=True, exist_ok=True)
            return path

        reference = reference_date or datetime.now()
        directory = self.base_dir / family / file_type
        if family == "NFE":
            status_folder = self._resolve_status_folder(family, file_type, normalized_status) or "autorizadas"
            directory = directory / status_folder / f"{reference:%Y}" / f"{reference:%m}"
        else:
            directory = directory / f"{reference:%Y}" / f"{reference:%m}"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def resolve_events_directory(
        self,
        document_family: str,
        reference_date: datetime | None = None,
    ) -> Path:
        """Return the events directory for the chosen family."""
        family = (document_family or "NFSE").upper()
        if family == "NFSE":
            path = self.exports_dir / "eventos"
        else:
            reference = reference_date or datetime.now()
            path = self.base_dir / family / "EVENTOS" / f"{reference:%Y}" / f"{reference:%m}"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def resolve_export_directory(
        self,
        document_family: str = "NFSE",
        reference_date: datetime | None = None,
    ) -> Path:
        """Return the export directory."""
        _ = document_family, reference_date
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        return self.exports_dir

    def resolve_logs_directory(self, reference_date: datetime | None = None) -> Path:
        """Return the shared logs directory."""
        _ = reference_date
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        return self.logs_dir

    def save_document(
        self,
        content: str | bytes,
        nsu: str,
        access_key: str | None,
        document_family: str,
        file_format: str,
        status: str,
        reference_date: datetime | None = None,
        extension: str | None = None,
        file_name: str | None = None,
    ) -> Path:
        """Persist a compatibility XML/PDF file outside the main NFSE flow."""
        normalized_format = (file_format or "XML").upper()
        if normalized_format == "PDF":
            if isinstance(content, str):
                raise ValueError("PDF content must be bytes, not str. Possible XML-to-PDF conversion bug.")
            if isinstance(content, bytes) and not content.startswith(b"%PDF"):
                raise ValueError("PDF content does not start with valid %PDF header. Refusing to save.")

        directory = self.resolve_document_directory(
            document_family=document_family,
            file_format=normalized_format,
            status=status,
            reference_date=reference_date,
        )
        ext = (extension or normalized_format or "xml").lower()
        filename = sanitize_filename(file_name) if file_name else self._build_legacy_filename(
            nsu=nsu,
            access_key=access_key,
            document_family=document_family,
            file_format=normalized_format,
            extension=ext,
        )
        file_path, had_collision = self._ensure_unique_path(directory / filename)
        if had_collision:
            logger.warning("Colisao de nome detectada. Novo caminho definido com sufixo: %s", file_path)

        if isinstance(content, bytes):
            file_path.write_bytes(content)
        else:
            file_path.write_text(content, encoding="utf-8")

        logger.info("Arquivo salvo. family=%s formato=%s caminho=%s", document_family, normalized_format, file_path)
        return file_path

    def save_event_xml(self, *args, **kwargs) -> Path:
        """Persist an event XML in the technical export area."""
        if args and len(args) >= 3:
            content = args[0]
            nsu = args[1]
            access_key = args[2]
        else:
            content = kwargs["content"]
            nsu = kwargs["nsu"]
            access_key = kwargs.get("access_key")

        document_family = kwargs.get("document_family", kwargs.get("family", "NFSE"))
        directory = self.resolve_events_directory(document_family)
        filename = self._build_legacy_filename(
            nsu=nsu,
            access_key=access_key,
            document_family=document_family,
            file_format="XML",
            extension="xml",
        )
        file_path, _ = self._ensure_unique_path(directory / filename)
        file_path.write_text(content, encoding="utf-8")
        logger.info("Evento XML salvo em %s", file_path)
        return file_path

    def save_export_file(
        self,
        content: bytes,
        filename: str,
        document_family: str = "NFSE",
        reference_date: datetime | None = None,
    ) -> Path:
        """Save a generated export file."""
        directory = self.resolve_export_directory(document_family, reference_date)
        file_path, _ = self._ensure_unique_path(directory / sanitize_filename(filename))
        file_path.write_bytes(content)
        logger.info("Exportacao salva em %s", file_path)
        return file_path

    def save_log_entry(
        self,
        log_content: str,
        filename: str,
        reference_date: datetime | None = None,
    ) -> Path:
        """Save an auxiliary log file."""
        directory = self.resolve_logs_directory(reference_date)
        file_path, _ = self._ensure_unique_path(directory / sanitize_filename(filename))
        file_path.write_text(log_content, encoding="utf-8")
        return file_path

    def list_files(self, document_family: str = "NFSE", file_format: str = "XML") -> list[Path]:
        """List files recursively for the requested family and format."""
        family = (document_family or "NFSE").upper()
        file_type = (file_format or "XML").upper()
        if family == "NFSE":
            directory = self.root_path
        else:
            directory = self.base_dir / family / file_type
        if not directory.exists():
            return []
        return [path for path in directory.rglob("*") if path.is_file()]

    def get_storage_info(self) -> dict[str, Any]:
        """Return quick info about the current clean storage structure."""
        required = self._required_directories()
        return {
            "base_dir": str(self.base_dir),
            "nfse_root": str(self.root_path),
            "logs_dir": str(self.logs_dir),
            "exports_dir": str(self.exports_dir),
            "quarantine_dir": str(self.network_quarantine_dir),
            "exists": self.base_dir.exists(),
            "required_folders_exist": all(path.exists() for path in required),
            "required_folders": [str(path) for path in required],
            "writable": self._is_writable(self.base_dir),
        }

    def save_xml(self, *args: Any, **kwargs: Any) -> SaveOutcome | Path:
        """Save either an operational NFS-e XML or a legacy payload."""
        if args and len(args) >= 2 and self._looks_like_nfse_document(args[0]):
            document = args[0]
            xml_content = args[1]
            payload = xml_content.encode("utf-8")
            return self._save_bytes(document=document, file_format="XML", payload=payload)

        if self._looks_like_nfse_document(kwargs.get("document")) and "xml_content" in kwargs:
            document = kwargs["document"]
            payload = kwargs["xml_content"].encode("utf-8")
            return self._save_bytes(document=document, file_format="XML", payload=payload)

        return self._save_legacy_document(file_format="XML", extension="xml", args=args, kwargs=kwargs)

    def save_raw_xml_cache(self, document: "NfseRemoteDocument", xml_content: str) -> SaveOutcome:
        """Keep the raw DFe XML by NSU in the local technical cache."""
        payload = xml_content.encode("utf-8")
        content_hash = hashlib.sha256(payload).hexdigest()
        identifier = document.nsu if document.nsu is not None else document.access_key or document.document_id
        filename = sanitize_filename(f"{identifier}.xml")
        directory = self.cache_dir / "dfe_raw"
        directory.mkdir(parents=True, exist_ok=True)
        target_path = directory / filename

        if target_path.exists():
            existing_hash = self._hash_file(target_path)
            if existing_hash == content_hash:
                return SaveOutcome(
                    status="already_exists",
                    path=target_path,
                    content_hash=content_hash,
                    size_bytes=target_path.stat().st_size,
                    message="XML bruto ja existente no cache tecnico.",
                )
            target_path = self._build_collision_path(target_path)

        target_path.write_bytes(payload)
        logger.info("XML bruto cacheado. caminho=%s", target_path)
        return SaveOutcome(
            status="saved",
            path=target_path,
            content_hash=content_hash,
            size_bytes=len(payload),
            message="XML bruto salvo no cache tecnico.",
        )

    def save_pdf(self, *args: Any, **kwargs: Any) -> SaveOutcome | Path:
        """Save either an operational NFS-e PDF or a legacy payload."""
        if args and len(args) >= 2 and self._looks_like_nfse_document(args[0]):
            document = args[0]
            pdf_content = args[1]
            return self._save_pdf_bytes(document=document, payload=pdf_content)

        if self._looks_like_nfse_document(kwargs.get("document")) and "pdf_content" in kwargs:
            return self._save_pdf_bytes(document=kwargs["document"], payload=kwargs["pdf_content"])

        return self._save_legacy_document(file_format="PDF", extension="pdf", args=args, kwargs=kwargs)

    def _save_legacy_document(
        self,
        *,
        file_format: str,
        extension: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> Path:
        content = kwargs["content"] if "content" in kwargs else args[0]
        nsu = kwargs["nsu"] if "nsu" in kwargs else args[1]
        access_key = kwargs.get("access_key", args[2] if len(args) > 2 else None)
        document_family = kwargs.get("document_family", kwargs.get("family", args[3] if len(args) > 3 else "NFSE"))
        status = kwargs.get("status", args[4] if len(args) > 4 else "recebida")
        reference_date = kwargs.get("reference_date", args[5] if len(args) > 5 else None)
        file_name = kwargs.get("file_name", args[6] if len(args) > 6 else None)
        return self.save_document(
            content=content,
            nsu=nsu,
            access_key=access_key,
            document_family=document_family,
            file_format=file_format,
            status=status,
            reference_date=reference_date,
            extension=extension,
            file_name=file_name,
        )

    def _save_bytes(self, *, document: "NfseRemoteDocument", file_format: str, payload: bytes) -> SaveOutcome:
        if document.query_type not in {"recebidas", "emitidas"}:
            raise ValueError("Documento sem classificacao segura nao deve ser salvo na pasta final.")

        directory = self._resolve_target_directory(query_type=document.query_type, file_format=file_format)
        filename = self._build_filename(document=document, file_format=file_format)
        content_hash = hashlib.sha256(payload).hexdigest()
        target_path = directory / filename
        existing_path = self._find_existing_nfse_file(directory, document)
        if existing_path is not None:
            logger.info(
                "Arquivo ja existe em disco, skip. formato=%s nsu=%s numero=%s caminho=%s",
                file_format,
                document.nsu,
                document.number,
                existing_path,
            )
            return SaveOutcome(
                status="already_exists",
                path=existing_path,
                content_hash=self._hash_file(existing_path),
                size_bytes=existing_path.stat().st_size,
                message="Arquivo ja existe em disco, skip.",
            )

        if target_path.exists():
            existing_hash = self._hash_file(target_path)
            if existing_hash == content_hash:
                return SaveOutcome(
                    status="already_exists",
                    path=target_path,
                    content_hash=content_hash,
                    size_bytes=target_path.stat().st_size,
                    message="Arquivo ja existente com o mesmo conteudo.",
                )
            target_path, existing_outcome = self._resolve_collision_target(
                target_path=target_path,
                content_hash=content_hash,
                payload=payload,
            )
            if existing_outcome is not None:
                return existing_outcome

        target_path.write_bytes(payload)
        logger.info("XML salvo. nsu=%s numero=%s caminho=%s", document.nsu, document.number, target_path)
        return SaveOutcome(
            status="saved",
            path=target_path,
            content_hash=content_hash,
            size_bytes=len(payload),
            message="Arquivo salvo com sucesso.",
        )

    def _save_pdf_bytes(self, *, document: "NfseRemoteDocument", payload: bytes) -> SaveOutcome:
        if document.query_type not in {"recebidas", "emitidas"}:
            raise ValueError("Documento sem classificacao segura nao deve ser salvo na pasta final.")

        validation = validate_pdf_bytes(payload)
        if not validation.valid:
            logger.warning("PDF invalido ignorado. nsu=%s motivo=%s", document.nsu, validation.reason)
            raise ValueError(f"PDF invalido nao sera salvo: {validation.reason}")

        directory = self._resolve_target_directory(query_type=document.query_type, file_format="PDF")
        filename = self._build_filename(document=document, file_format="PDF")
        target_path = directory / filename
        content_hash = hashlib.sha256(payload).hexdigest()
        existing_path = self._find_existing_nfse_file(directory, document)
        if existing_path is not None:
            logger.info(
                "Arquivo ja existe em disco, skip. formato=PDF nsu=%s numero=%s caminho=%s",
                document.nsu,
                document.number,
                existing_path,
            )
            return SaveOutcome(
                status="already_exists",
                path=existing_path,
                content_hash=self._hash_file(existing_path),
                size_bytes=existing_path.stat().st_size,
                message="Arquivo ja existe em disco, skip.",
            )

        if target_path.exists():
            existing_validation = validate_pdf_file(target_path)
            if existing_validation.valid and self._hash_file(target_path) == content_hash:
                return SaveOutcome(
                    status="already_exists",
                    path=target_path,
                    content_hash=content_hash,
                    size_bytes=target_path.stat().st_size,
                    message="PDF ja existente e valido.",
                )
            if not existing_validation.valid:
                self.quarantine_pdf(target_path, reason=existing_validation.reason or "pdf_invalido")
            else:
                target_path, existing_outcome = self._resolve_collision_target(
                    target_path=target_path,
                    content_hash=content_hash,
                    payload=payload,
                )
                if existing_outcome is not None:
                    return existing_outcome

        temp_path = target_path.with_name(f".{target_path.name}.{content_hash[:8]}.tmp")
        logger.info("Salvando PDF em arquivo temporario. temporario=%s final=%s", temp_path, target_path)
        temp_path.write_bytes(payload)
        temp_validation = validate_pdf_file(temp_path)
        if not temp_validation.valid:
            self.quarantine_pdf(temp_path, reason=temp_validation.reason or "pdf_temporario_invalido")
            logger.warning("PDF temporario invalido ignorado. nsu=%s motivo=%s", document.nsu, temp_validation.reason)
            raise ValueError(f"PDF temporario invalido: {temp_validation.reason}")

        temp_path.replace(target_path)
        logger.info("PDF salvo. nsu=%s numero=%s caminho=%s", document.nsu, document.number, target_path)
        return SaveOutcome(
            status="saved",
            path=target_path,
            content_hash=content_hash,
            size_bytes=target_path.stat().st_size,
            message="PDF valido salvo com sucesso.",
        )

    def quarantine_pdf(self, file_path: Path, *, reason: str) -> Path | None:
        """Move an invalid PDF to the shared quarantine tree."""
        if not file_path.exists():
            return None
        timestamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        target = self.network_quarantine_dir / "pdf_invalid" / timestamp / file_path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(file_path), str(target))
        logger.warning("PDF movido para quarentena. origem=%s destino=%s motivo=%s", file_path, target, reason)
        return target

    def _resolve_target_directory(self, *, query_type: str, file_format: str) -> Path:
        branch = "RECEBIDAS" if query_type == "recebidas" else "EMITIDAS"
        directory = self.root_path / branch / file_format.upper()
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    @staticmethod
    def _build_filename(document: "NfseRemoteDocument", file_format: str) -> str:
        issue_date = document.issue_date.strftime("%Y-%m-%d")
        number = document.number or document.access_key or f"NSU{document.nsu or document.document_id or 'SEM_NUMERO'}"
        return build_file_name(file_format, issue_date, str(number), document.recipient_name or "")

    def _find_existing_nfse_file(self, directory: Path, document: "NfseRemoteDocument") -> Path | None:
        for token in self._document_existing_tokens(document):
            if not file_already_exists_on_disk(directory, token):
                continue
            existing = self._find_first_file_containing(directory, token)
            if existing is not None:
                return existing
        return None

    @classmethod
    def _document_existing_tokens(cls, document: "NfseRemoteDocument") -> list[str]:
        issue_date = document.issue_date.strftime("%Y-%m-%d")
        number = sanitize_filename(str(document.number or "")).strip("_")
        tokens: list[str] = []
        if number:
            tokens.append(f"{issue_date}-{number}")
            if len(number) >= 3:
                tokens.append(number)
        if document.access_key:
            key = sanitize_filename(str(document.access_key))
            tokens.append(key)
            if len(key) > 8:
                tokens.append(key[-8:])
        if not tokens and document.nsu is not None:
            tokens.append(str(document.nsu))
        return [token for index, token in enumerate(tokens) if token and token not in tokens[:index]]

    @staticmethod
    def _find_first_file_containing(directory: Path, token: str) -> Path | None:
        normalized_token = sanitize_filename(str(token or "")).upper()
        if not normalized_token:
            return None
        try:
            for candidate in directory.iterdir():
                if candidate.is_file() and normalized_token in candidate.name.upper():
                    return candidate
        except OSError as exc:
            logger.warning("Nao foi possivel listar pasta para verificar duplicidade. pasta=%s erro=%s", directory, exc)
        return None

    @staticmethod
    def _looks_like_nfse_document(candidate: Any) -> bool:
        return candidate is not None and all(
            hasattr(candidate, attribute)
            for attribute in ("query_type", "issue_date", "number", "issuer_cnpj", "recipient_cnpj")
        )

    def _resolve_collision_target(
        self,
        *,
        target_path: Path,
        content_hash: str,
        payload: bytes,
    ) -> tuple[Path, SaveOutcome | None]:
        if self.collision_policy == "overwrite":
            target_path.write_bytes(payload)
            return target_path, SaveOutcome(
                status="saved",
                path=target_path,
                content_hash=content_hash,
                size_bytes=len(payload),
                message="Arquivo existente foi sobrescrito por politica configurada.",
            )

        if self.collision_policy == "skip":
            logger.info("Arquivo mantido por politica de colisao=skip. caminho=%s", target_path)
            return target_path, SaveOutcome(
                status="already_exists",
                path=target_path,
                content_hash=self._hash_file(target_path),
                size_bytes=target_path.stat().st_size,
                message="Arquivo existente mantido por politica de colisao=skip.",
            )

        if self.collision_policy == "suffix":
            suffix_path = self._build_collision_path(target_path)
            logger.warning("Colisao resolvida com sufixo numerico. origem=%s destino=%s", target_path, suffix_path)
            return suffix_path, None

        return target_path, None

    @staticmethod
    def _build_collision_path(file_path: Path) -> Path:
        counter = 2
        while True:
            candidate = file_path.with_name(f"{file_path.stem}_{counter}{file_path.suffix}")
            if not candidate.exists():
                return candidate
            counter += 1

    @staticmethod
    def _hash_file(file_path: Path) -> str:
        digest = hashlib.sha256()
        with file_path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _resolve_status_folder(document_family: str, file_format: str, status: str) -> Optional[str]:
        nfe_xml = {
            "autorizada": "autorizadas",
            "autorizado": "autorizadas",
            "cancelada": "canceladas",
            "cancelado": "canceladas",
            "resumo": "resumos",
            "resumida": "resumos",
        }
        nfe_pdf = {
            "autorizada": "danfe",
            "autorizado": "danfe",
            "cancelada": "canceladas",
            "cancelado": "canceladas",
        }
        if document_family == "NFE" and file_format == "XML":
            return nfe_xml.get(status, "autorizadas")
        if document_family == "NFE" and file_format == "PDF":
            return nfe_pdf.get(status, "danfe")
        return None

    def _is_inside_allowed_support_folder(self, path: Path) -> bool:
        support_roots = {
            self.logs_dir.resolve(),
            self.exports_dir.resolve(),
            self.network_quarantine_dir.resolve(),
            self.shared_runtime_dir.resolve(),
            self.runtime_certificates_dir.resolve(),
            self.runtime_dir.resolve(),
            self.cache_dir.resolve(),
            self.quarantine_dir.resolve(),
        }
        resolved = path.resolve()
        return any(root == resolved or root in resolved.parents for root in support_roots)

    @staticmethod
    def _is_writable(path: Path) -> bool:
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return True
        except OSError:
            return False


storage_manager = StorageService()

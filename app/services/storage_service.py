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
from app.utils import logger, sanitize_filename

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
    """Persist XML/PDF files in the simplified shared NFS-e structure."""

    FAMILY_ROOTS = ("NFE", "NFSE", "CTE", "MDFE")
    NFSE_STATUSES = ("EMITIDAS", "RECEBIDAS")
    NFSE_FILE_TYPES = ("XML", "PDF")

    def __init__(self, root_path: str | Path | None = None) -> None:
        self.base_dir, self.root_path, runtime_dir = self._resolve_paths(root_path)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.root_path.mkdir(parents=True, exist_ok=True)
        self.cache_dir = runtime_dir / "cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.quarantine_dir = runtime_dir / "quarantine"
        self.quarantine_dir.mkdir(parents=True, exist_ok=True)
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

        runtime_dir = base_dir / "CONFIG" / "NFSE_RUNTIME"
        return base_dir, nfse_root, runtime_dir

    def ensure_base_structure(self) -> None:
        """Create the predictable directory skeleton used by the downloader."""
        for folder in ("LOGS", "CONFIG"):
            (self.base_dir / folder).mkdir(parents=True, exist_ok=True)

        for family in ("NFE", "CTE", "MDFE"):
            family_root = self.base_dir / family
            (family_root / "XML").mkdir(parents=True, exist_ok=True)
            (family_root / "PDF").mkdir(parents=True, exist_ok=True)
            (family_root / "EVENTOS").mkdir(parents=True, exist_ok=True)
            (family_root / "EXPORTACOES").mkdir(parents=True, exist_ok=True)

        for status_dir in ("autorizadas", "canceladas", "resumos"):
            (self.base_dir / "NFE" / "XML" / status_dir).mkdir(parents=True, exist_ok=True)
        for status_dir in ("danfe", "canceladas"):
            (self.base_dir / "NFE" / "PDF" / status_dir).mkdir(parents=True, exist_ok=True)

        for status_dir in self.NFSE_STATUSES:
            for file_type in self.NFSE_FILE_TYPES:
                (self.base_dir / "NFSE" / status_dir / file_type).mkdir(parents=True, exist_ok=True)

        (self.base_dir / "EXPORTACOES" / "NFSE").mkdir(parents=True, exist_ok=True)
        (self.base_dir / "EVENTOS" / "NFSE").mkdir(parents=True, exist_ok=True)

    def resolve_document_directory(
        self,
        document_family: str,
        file_format: str,
        status: str,
        reference_date: datetime | None = None,
    ) -> Path:
        """Resolve the target directory from family, format, status and date."""
        family = (document_family or "NFE").upper()
        file_type = (file_format or "XML").upper()
        normalized_status = (status or "autorizada").strip().lower()
        reference = reference_date or datetime.now()

        if family not in self.FAMILY_ROOTS:
            family = "NFE"

        directory = self.base_dir / family / file_type
        status_folder = self._resolve_status_folder(family, file_type, normalized_status)
        if status_folder:
            if family == "NFSE":
                directory = self.base_dir / family / status_folder / file_type
            else:
                directory = directory / status_folder

        directory = directory / f"{reference:%Y}" / f"{reference:%m}"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def resolve_events_directory(
        self,
        document_family: str,
        reference_date: datetime | None = None,
    ) -> Path:
        """Return the events directory for the chosen family."""
        family = (document_family or "NFE").upper()
        if family not in self.FAMILY_ROOTS:
            family = "NFE"
        reference = reference_date or datetime.now()
        if family == "NFSE":
            path = self.base_dir / "EVENTOS" / family / f"{reference:%Y}" / f"{reference:%m}"
        else:
            path = self.base_dir / family / "EVENTOS" / f"{reference:%Y}" / f"{reference:%m}"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def resolve_export_directory(
        self,
        document_family: str = "NFE",
        reference_date: datetime | None = None,
    ) -> Path:
        """Return the export directory for a family and month."""
        family = (document_family or "NFE").upper()
        if family not in self.FAMILY_ROOTS:
            family = "NFE"

        reference = reference_date or datetime.now()
        if family == "NFSE":
            path = self.base_dir / "EXPORTACOES" / family / f"{reference:%Y}" / f"{reference:%m}"
        else:
            path = self.base_dir / family / "EXPORTACOES" / f"{reference:%Y}" / f"{reference:%m}"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def resolve_logs_directory(self, reference_date: datetime | None = None) -> Path:
        """Return the shared logs directory by month."""
        reference = reference_date or datetime.now()
        path = self.base_dir / "LOGS" / f"{reference:%Y}" / f"{reference:%m}"
        path.mkdir(parents=True, exist_ok=True)
        return path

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
        """Persist an XML or PDF file in the mapped directory tree."""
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

        logger.info("Arquivo salvo em %s", file_path)
        return file_path

    def save_event_xml(
        self,
        *args,
        **kwargs,
    ) -> Path:
        """Persist an event XML in the dedicated EVENTOS tree."""
        if args and len(args) >= 3:
            content = args[0]
            nsu = args[1]
            access_key = args[2]
        else:
            content = kwargs["content"]
            nsu = kwargs["nsu"]
            access_key = kwargs.get("access_key")

        document_family = kwargs.get("document_family", kwargs.get("family", "NFE"))
        reference_date = kwargs.get("reference_date")

        directory = self.resolve_events_directory(document_family, reference_date)
        filename = self._build_legacy_filename(
            nsu=nsu,
            access_key=access_key,
            document_family=document_family,
            file_format="XML",
            extension="xml",
        )
        file_path, had_collision = self._ensure_unique_path(directory / filename)
        if had_collision:
            logger.warning("Colisao de nome detectada para evento. Novo caminho definido com sufixo: %s", file_path)
        file_path.write_text(content, encoding="utf-8")
        logger.info("Evento salvo em %s", file_path)
        return file_path

    def save_export_file(
        self,
        content: bytes,
        filename: str,
        document_family: str = "NFE",
        reference_date: datetime | None = None,
    ) -> Path:
        """Save a generated ZIP export."""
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
        """Save an auxiliary processing log file."""
        directory = self.resolve_logs_directory(reference_date)
        file_path, _ = self._ensure_unique_path(directory / sanitize_filename(filename))
        file_path.write_text(log_content, encoding="utf-8")
        return file_path

    def list_files(
        self,
        document_family: str = "NFE",
        file_format: str = "XML",
    ) -> list[Path]:
        """List files recursively for a family and format."""
        family = (document_family or "NFE").upper()
        file_type = (file_format or "XML").upper()
        if family == "NFSE":
            directory = self.base_dir / family
        else:
            directory = self.base_dir / family / file_type
        if not directory.exists():
            return []
        return [path for path in directory.rglob("*") if path.is_file()]

    def get_storage_info(self) -> dict:
        """Return quick info used by diagnostics or tests."""
        info = {
            "base_dir": str(self.base_dir),
            "exists": self.base_dir.exists(),
            "families": {},
        }

        for family in self.FAMILY_ROOTS:
            family_root = self.base_dir / family
            files = [path for path in family_root.rglob("*") if path.is_file()] if family_root.exists() else []
            info["families"][family] = {
                "path": str(family_root),
                "file_count": len(files),
                "size_bytes": sum(path.stat().st_size for path in files),
            }

        return info

    def audit_structure(self) -> dict:
        """Inspect the NFSE tree and report unexpected folders and misplaced files."""
        nfse_root = self.base_dir / "NFSE"
        expected_paths = [
            nfse_root / "EMITIDAS" / "XML",
            nfse_root / "EMITIDAS" / "PDF",
            nfse_root / "RECEBIDAS" / "XML",
            nfse_root / "RECEBIDAS" / "PDF",
        ]
        expected_set = set(expected_paths)

        audit = {
            "expected_folders": [
                {"path": str(path), "exists": path.exists()}
                for path in expected_paths
            ],
            "unexpected_folders": [],
            "misplaced_files": [],
        }

        if not nfse_root.exists():
            return audit

        for path in nfse_root.rglob("*"):
            if path.is_dir() and path not in expected_set:
                audit["unexpected_folders"].append(str(path))
                logger.warning("Pasta inesperada encontrada no NFSE root: %s", path)
            elif path.is_file() and path.parent not in expected_set:
                audit["misplaced_files"].append(str(path))
                logger.warning("Arquivo fora da estrutura esperada encontrado: %s", path)

        return audit

    def rebuild_clean_structure(self) -> dict:
        """Move misplaced files into the clean NFSE structure and remove empty legacy folders."""
        audit = self.audit_structure()
        moved = 0
        removed_folders = 0
        errors: list[str] = []

        for file_path_text in audit["misplaced_files"]:
            file_path = Path(file_path_text)
            try:
                target_dir = self._resolve_nfse_clean_target(file_path)
                if target_dir is None:
                    errors.append(f"Nao foi possivel inferir destino para {file_path}")
                    continue

                target_dir.mkdir(parents=True, exist_ok=True)
                target_path = self._ensure_unique_path(target_dir / file_path.name)[0]
                shutil.move(str(file_path), str(target_path))
                logger.info("Arquivo movido para estrutura limpa: %s -> %s", file_path, target_path)
                moved += 1
            except Exception as exc:
                error_message = f"Falha ao mover {file_path}: {exc}"
                logger.error(error_message)
                errors.append(error_message)

        for folder_text in sorted(audit["unexpected_folders"], key=lambda value: len(Path(value).parts), reverse=True):
            folder = Path(folder_text)
            try:
                if folder.exists() and folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
                    logger.info("Pasta inesperada removida por estar vazia: %s", folder)
                    removed_folders += 1
            except Exception as exc:
                error_message = f"Falha ao remover pasta {folder}: {exc}"
                logger.error(error_message)
                errors.append(error_message)

        return {"moved": moved, "removed_folders": removed_folders, "errors": errors}

    def rebuild_nfse_structure(self) -> Path:
        """Delete and recreate only the NFS-e tree in the simplified layout."""
        nfse_root = (self.base_dir / "NFSE").resolve()
        base_root = self.base_dir.resolve()

        if nfse_root == base_root or base_root not in nfse_root.parents:
            raise ValueError(f"Caminho NFSE inseguro para limpeza: {nfse_root}")

        if nfse_root.exists():
            shutil.rmtree(nfse_root)
            logger.warning("Estrutura antiga de NFS-e removida para recriacao limpa: %s", nfse_root)

        for status_dir in self.NFSE_STATUSES:
            for file_type in self.NFSE_FILE_TYPES:
                (nfse_root / status_dir / file_type).mkdir(parents=True, exist_ok=True)

        logger.info("Estrutura simplificada de NFS-e recriada em %s", nfse_root)
        return nfse_root

    def _resolve_nfse_clean_target(self, file_path: Path) -> Path | None:
        suffix = file_path.suffix.lower()
        if suffix not in {".xml", ".pdf"}:
            return None

        status = None
        for ancestor in file_path.parents:
            if ancestor.name.upper() in self.NFSE_STATUSES:
                status = ancestor.name.upper()
                break

        if status is None:
            return None

        file_type = "XML" if suffix == ".xml" else "PDF"
        return self.base_dir / "NFSE" / status / file_type

    @staticmethod
    def _build_legacy_filename(
        nsu: str,
        access_key: str | None,
        document_family: str,
        file_format: str,
        extension: str,
    ) -> str:
        base_name = f"{nsu}_{access_key}" if access_key else f"{document_family}_{file_format}_{nsu}"
        return sanitize_filename(f"{base_name}.{extension}")

    @staticmethod
    def _ensure_unique_path(file_path: Path) -> tuple[Path, bool]:
        if not file_path.exists():
            return file_path, False

        counter = 1
        while True:
            candidate = file_path.with_name(f"{file_path.stem}_{counter}{file_path.suffix}")
            if not candidate.exists():
                return candidate, True
            counter += 1

    @staticmethod
    def _resolve_status_folder(
        document_family: str,
        file_format: str,
        status: str,
    ) -> Optional[str]:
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
        nfse = {
            "emitida": "EMITIDAS",
            "emitido": "EMITIDAS",
            "recebida": "RECEBIDAS",
            "recebido": "RECEBIDAS",
        }

        if document_family == "NFE" and file_format == "XML":
            return nfe_xml.get(status, "autorizadas")
        if document_family == "NFE" and file_format == "PDF":
            return nfe_pdf.get(status, "danfe")
        if document_family == "NFSE":
            return nfse.get(status, "RECEBIDAS")

        return None

    def save_xml(self, *args: Any, **kwargs: Any) -> SaveOutcome | Path:
        """Save either an operational NFS-e XML or a legacy NF-e XML payload."""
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
        """Keep the raw DFe XML by NSU for audit/reclassification without polluting final folders."""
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
        return SaveOutcome(
            status="saved",
            path=target_path,
            content_hash=content_hash,
            size_bytes=len(payload),
            message="XML bruto salvo no cache tecnico.",
        )

    def save_pdf(self, *args: Any, **kwargs: Any) -> SaveOutcome | Path:
        """Save either an operational NFS-e PDF or a legacy NF-e PDF payload."""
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
        document_family = kwargs.get("document_family", kwargs.get("family", args[3] if len(args) > 3 else "NFE"))
        status = kwargs.get("status", args[4] if len(args) > 4 else "autorizada")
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

    def _save_bytes(
        self,
        *,
        document: "NfseRemoteDocument",
        file_format: str,
        payload: bytes,
    ) -> SaveOutcome:
        if document.query_type not in {"recebidas", "emitidas"}:
            raise ValueError("Documento sem classificacao segura nao deve ser salvo na pasta final.")

        directory = self._resolve_target_directory(
            query_type=document.query_type,
            file_format=file_format,
            issue_date=document.issue_date,
        )
        filename = self._build_filename(document=document, file_format=file_format)
        content_hash = hashlib.sha256(payload).hexdigest()
        target_path = directory / filename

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
        return SaveOutcome(
            status="saved",
            path=target_path,
            content_hash=content_hash,
            size_bytes=len(payload),
            message="Arquivo salvo com sucesso.",
        )

    def _save_pdf_bytes(
        self,
        *,
        document: "NfseRemoteDocument",
        payload: bytes,
    ) -> SaveOutcome:
        if document.query_type not in {"recebidas", "emitidas"}:
            raise ValueError("Documento sem classificacao segura nao deve ser salvo na pasta final.")

        validation = validate_pdf_bytes(payload)
        if not validation.valid:
            raise ValueError(f"PDF invalido nao sera salvo: {validation.reason}")

        directory = self._resolve_target_directory(
            query_type=document.query_type,
            file_format="PDF",
            issue_date=document.issue_date,
        )
        filename = self._build_filename(document=document, file_format="PDF")
        target_path = directory / filename
        content_hash = hashlib.sha256(payload).hexdigest()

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
            raise ValueError(f"PDF temporario invalido: {temp_validation.reason}")

        temp_path.replace(target_path)
        logger.info("PDF validado e movido para destino final. final=%s", target_path)
        return SaveOutcome(
            status="saved",
            path=target_path,
            content_hash=content_hash,
            size_bytes=target_path.stat().st_size,
            message="PDF valido salvo com sucesso.",
        )

    def quarantine_pdf(self, file_path: Path, *, reason: str) -> Path | None:
        """Move an invalid PDF to the quarantine tree, preserving the relative path when possible."""
        if not file_path.exists():
            return None
        timestamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        try:
            relative = file_path.relative_to(self.root_path)
        except ValueError:
            relative = Path(file_path.name)
        target = self.quarantine_dir / "pdf_blank" / timestamp / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(file_path), str(target))
        logger.warning("PDF movido para quarentena. origem=%s destino=%s motivo=%s", file_path, target, reason)
        return target

    def _resolve_target_directory(
        self,
        *,
        query_type: str,
        file_format: str,
        issue_date: datetime,
    ) -> Path:
        branch = "RECEBIDAS" if query_type == "recebidas" else "EMITIDAS"
        directory = self.root_path / branch / file_format.upper() / f"{issue_date:%Y}" / f"{issue_date:%m}"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    @staticmethod
    def _build_filename(document: "NfseRemoteDocument", file_format: str) -> str:
        document_type = "RECEBIDA" if document.query_type == "recebidas" else "EMITIDA"
        principal_cnpj = (
            document.issuer_cnpj if document.query_type == "recebidas" else document.recipient_cnpj
        ) or "SEM_CNPJ"
        number = document.number or document.access_key or f"NSU{document.nsu or 0}"
        base_name = sanitize_filename(
            f"NFSE_{document_type}_{document.issue_date:%Y-%m-%d}_{principal_cnpj}_{number}"
        )
        suffix = f".{file_format.lower()}"
        safe_stem = base_name[: max(1, 200 - len(suffix))]
        return f"{safe_stem}{suffix}"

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


storage_manager = StorageService()

"""
Physical storage management for fiscal documents.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import shutil
from typing import Optional

from app.config import settings
from app.utils import db_now, logger, sanitize_filename


class StorageManager:
    """Resolve directories and persist files in the fiscal tree."""

    FAMILY_ROOTS = ("NFE", "NFSE", "CTE", "MDFE")

    def __init__(self, base_dir: str | None = None):
        self.base_dir = settings.resolve_path(base_dir) if base_dir else settings.get_storage_base_path()
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.ensure_base_structure()
        logger.info("Storage root ready at %s", self.base_dir)

    def ensure_base_structure(self) -> None:
        """Create the predictable directory skeleton used by the mock flow."""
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

        for status_dir in ("EMITIDAS", "RECEBIDAS"):
            (self.base_dir / "NFSE" / status_dir / "XML").mkdir(parents=True, exist_ok=True)
            (self.base_dir / "NFSE" / status_dir / "PDF").mkdir(parents=True, exist_ok=True)

        (self.base_dir / "EXPORTACOES" / "NFSE").mkdir(parents=True, exist_ok=True)
        (self.base_dir / "EVENTOS" / "NFSE").mkdir(parents=True, exist_ok=True)

    def rebuild_nfse_structure(self) -> Path:
        """Delete and recreate only the NFS-e tree in the simplified layout."""
        nfse_root = (self.base_dir / "NFSE").resolve()
        base_root = self.base_dir.resolve()

        if nfse_root == base_root or base_root not in nfse_root.parents:
            raise ValueError(f"Caminho NFSE inseguro para limpeza: {nfse_root}")

        if nfse_root.exists():
            shutil.rmtree(nfse_root)
            logger.warning("Estrutura antiga de NFS-e removida para recriacao limpa: %s", nfse_root)

        for status_dir in ("RECEBIDAS", "EMITIDAS"):
            (nfse_root / status_dir / "XML").mkdir(parents=True, exist_ok=True)
            (nfse_root / status_dir / "PDF").mkdir(parents=True, exist_ok=True)

        logger.info("Estrutura simplificada de NFS-e recriada em %s", nfse_root)
        return nfse_root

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
        reference = reference_date or db_now()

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
        reference = reference_date or db_now()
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

        reference = reference_date or db_now()
        if family == "NFSE":
            path = self.base_dir / "EXPORTACOES" / family / f"{reference:%Y}" / f"{reference:%m}"
        else:
            path = self.base_dir / family / "EXPORTACOES" / f"{reference:%Y}" / f"{reference:%m}"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def resolve_logs_directory(self, reference_date: datetime | None = None) -> Path:
        """Return the shared logs directory by month."""
        reference = reference_date or db_now()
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
        directory = self.resolve_document_directory(
            document_family=document_family,
            file_format=file_format,
            status=status,
            reference_date=reference_date,
        )

        ext = (extension or file_format or "xml").lower()
        filename = sanitize_filename(file_name) if file_name else self._build_filename(
            nsu=nsu,
            access_key=access_key,
            document_family=document_family,
            file_format=file_format,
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

    def save_xml(
        self,
        content: str,
        nsu: str,
        access_key: str | None,
        document_family: str,
        status: str,
        reference_date: datetime | None = None,
        file_name: str | None = None,
    ) -> Path:
        """Compatibility wrapper for XML files."""
        return self.save_document(
            content=content,
            nsu=nsu,
            access_key=access_key,
            document_family=document_family,
            file_format="XML",
            status=status,
            reference_date=reference_date,
            extension="xml",
            file_name=file_name,
        )

    def save_pdf(
        self,
        content: bytes,
        nsu: str,
        access_key: str | None,
        document_family: str,
        status: str,
        reference_date: datetime | None = None,
        file_name: str | None = None,
    ) -> Path:
        """Persist a PDF companion file."""
        return self.save_document(
            content=content,
            nsu=nsu,
            access_key=access_key,
            document_family=document_family,
            file_format="PDF",
            status=status,
            reference_date=reference_date,
            extension="pdf",
            file_name=file_name,
        )

    def save_event_xml(
        self,
        content: str,
        nsu: str,
        access_key: str | None,
        document_family: str,
        reference_date: datetime | None = None,
    ) -> Path:
        """Persist an event XML in the dedicated EVENTOS tree."""
        directory = self.resolve_events_directory(document_family, reference_date)
        filename = self._build_filename(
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

    @staticmethod
    def _build_filename(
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


storage_manager = StorageManager()

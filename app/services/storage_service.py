"""Dedicated storage helpers for the operational NFS-e downloader."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
from pathlib import Path
import shutil
from typing import TYPE_CHECKING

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

    def __init__(self, root_path: Path | None = None) -> None:
        self.root_path = root_path or settings.get_nfse_root_path()
        self.root_path.mkdir(parents=True, exist_ok=True)
        self.cache_dir = settings.get_nfse_cache_dir()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.quarantine_dir = settings.get_nfse_quarantine_dir()
        self.quarantine_dir.mkdir(parents=True, exist_ok=True)
        self.collision_policy = str(getattr(settings, "nfse_collision_policy", "skip") or "skip").strip().lower()
        if self.collision_policy not in {"skip", "overwrite", "suffix"}:
            self.collision_policy = "skip"

    def get_root_path(self) -> Path:
        """Return the shared NFS-e root."""
        return self.root_path

    def save_xml(self, document: "NfseRemoteDocument", xml_content: str) -> SaveOutcome:
        """Save the official XML in the correct year/month folder."""
        payload = xml_content.encode("utf-8")
        return self._save_bytes(document=document, file_format="XML", payload=payload)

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

    def save_pdf(self, document: "NfseRemoteDocument", pdf_content: bytes) -> SaveOutcome:
        """Save the official or fallback PDF in the correct year/month folder."""
        return self._save_pdf_bytes(document=document, payload=pdf_content)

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
                    content_hash=self._hash_file(target_path),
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

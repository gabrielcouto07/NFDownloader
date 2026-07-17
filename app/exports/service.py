"""Atomic, collision-safe cache export for local and UNC destinations."""

from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from app.catalog.models import CatalogDocument
from app.domain.enums import FileStatus
from app.downloads.destination import validate_writable_destination
from app.downloads.naming import build_note_base_name, build_note_file_name
from app.downloads.quarantine import quarantine_file
from app.downloads.validator import validate_pdf_file, validate_xml_file
from app.exports.models import ExportFileResult, ExportOptions, ExportSummary
from app.persistence.database import LocalDatabase


class ExportService:
    def __init__(self, database: LocalDatabase):
        self.database = database

    def export(
        self,
        documents: Iterable[CatalogDocument],
        *,
        formats: tuple[str, ...],
        options: ExportOptions,
    ) -> ExportSummary:
        destination = validate_writable_destination(options.root)
        if not destination.valid:
            raise ValueError(destination.message)
        normalized_formats = tuple(dict.fromkeys(value.lower().lstrip(".") for value in formats))
        if not normalized_formats or any(value not in {"xml", "pdf"} for value in normalized_formats):
            raise ValueError("Escolha XML, PDF ou ambos.")
        results: list[ExportFileResult] = []
        for document in documents:
            for extension in normalized_formats:
                result = self._export_one(document, extension, options)
                results.append(result)
                self._record_history(result)
        return ExportSummary(tuple(results))

    def _export_one(
        self,
        document: CatalogDocument,
        extension: str,
        options: ExportOptions,
    ) -> ExportFileResult:
        source_value = (
            document.xml_cache_path if extension == "xml" else document.official_pdf_cache_path
        )
        if not source_value:
            return ExportFileResult(
                document.id,
                extension,
                FileStatus.UNAVAILABLE,
                None,
                None,
                "PDF oficial indisponível para esta nota." if extension == "pdf" else "XML não está no cache.",
            )
        source = Path(source_value)
        validator = validate_xml_file if extension == "xml" else validate_pdf_file
        source_validation = validator(source)
        if not source_validation.valid:
            return ExportFileResult(
                document.id,
                extension,
                FileStatus.INVALID,
                None,
                None,
                source_validation.reason,
            )
        digest = self._sha256(source)
        directory = self._directory(document, extension, options)
        directory.mkdir(parents=True, exist_ok=True)
        base_name = build_note_base_name(
            issue_date=document.issue_date,
            note_number=document.document_number,
            issuer_cnpj=document.issuer_cnpj,
            cancelled=document.is_cancelled,
            fallback_identity=document.access_key or document.xml_sha256,
        )
        candidate = directory / build_note_file_name(base_name, extension)
        quarantine_root = options.root / ".quarantine"
        if candidate.exists():
            if validator(candidate).valid:
                existing_hash = self._sha256(candidate)
                if existing_hash == digest:
                    return ExportFileResult(
                        document.id,
                        extension,
                        FileStatus.ALREADY_EXISTS,
                        candidate,
                        digest,
                    )
                candidate = candidate.with_name(
                    f"{candidate.stem}-{digest[:8]}{candidate.suffix}"
                )
                if candidate.exists() and validator(candidate).valid and self._sha256(candidate) == digest:
                    return ExportFileResult(
                        document.id,
                        extension,
                        FileStatus.ALREADY_EXISTS,
                        candidate,
                        digest,
                    )
            else:
                quarantine_file(candidate, quarantine_root)
        partial = candidate.parent / f".fiscal-{uuid.uuid4().hex[:8]}.part"
        try:
            with source.open("rb") as reader, partial.open("xb") as writer:
                shutil.copyfileobj(reader, writer, length=1024 * 1024)
                writer.flush()
                os.fsync(writer.fileno())
            if not validator(partial).valid:
                quarantine_file(partial, quarantine_root)
                return ExportFileResult(
                    document.id,
                    extension,
                    FileStatus.INVALID,
                    None,
                    None,
                    "A cópia temporária falhou na validação.",
                )
            os.replace(partial, candidate)
        finally:
            partial.unlink(missing_ok=True)
        return ExportFileResult(
            document.id,
            extension,
            FileStatus.DOWNLOADED,
            candidate,
            digest,
        )

    @staticmethod
    def _directory(
        document: CatalogDocument,
        extension: str,
        options: ExportOptions,
    ) -> Path:
        path = options.root
        if options.separate_directions:
            path /= "RECEBIDAS" if document.direction.value == "recebida" else "EMITIDAS"
        if options.create_period_folder:
            path /= f"{options.date_from.isoformat()}_a_{options.date_to.isoformat()}"
        if options.separate_status:
            path /= "CANCELADAS" if document.is_cancelled else "ATIVAS"
        if options.separate_formats:
            path /= extension.upper()
        return path

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _record_history(self, result: ExportFileResult) -> None:
        if result.path is None or result.sha256 is None:
            return
        with self.database.connect() as connection:
            if not connection.execute(
                "SELECT 1 FROM nfse_document WHERE id=?", (result.document_id,)
            ).fetchone():
                return
            connection.execute(
                """
                INSERT INTO export_history(
                    document_id, format, destination_path, content_sha256, status, exported_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(document_id, format, destination_path, content_sha256)
                DO UPDATE SET status=excluded.status, exported_at=excluded.exported_at
                """,
                (
                    result.document_id,
                    result.format,
                    str(result.path),
                    result.sha256,
                    result.status.value,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

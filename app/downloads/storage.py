"""Validated, duplicate-safe and atomic storage for portal downloads."""

from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from app.domain.enums import FileStatus, NoteDirection
from app.domain.note import PortalNote
from app.domain.operation import DestinationOptions
from app.downloads.naming import build_note_base_name, build_note_file_name
from app.downloads.quarantine import quarantine_file
from app.downloads.validator import FileValidation, validate_pdf_file, validate_xml_file


@dataclass(frozen=True)
class StoredFileResult:
    status: FileStatus
    path: Path | None
    sha256: str | None
    validation: FileValidation
    quarantine_path: Path | None = None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prepare_operation_temp(temp_root: Path, operation_id: str | None = None) -> Path:
    safe_id = operation_id or uuid.uuid4().hex
    path = temp_root / safe_id
    path.mkdir(parents=True, exist_ok=False)
    return path


def cleanup_operation_temp(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)


def operation_format_directory(
    options: DestinationOptions,
    *,
    direction: NoteDirection,
    date_from: date,
    date_to: date,
    extension: str,
) -> Path:
    path = options.root
    if options.separate_directions:
        path /= "RECEBIDAS" if direction == NoteDirection.RECEIVED else "EMITIDAS"
    if options.create_period_folder:
        path /= f"{date_from.isoformat()}_a_{date_to.isoformat()}"
    if options.create_format_folders:
        path /= extension.upper().lstrip(".")
    path.mkdir(parents=True, exist_ok=True)
    return path


def store_validated_download(
    source: Path,
    *,
    note: PortalNote,
    extension: str,
    options: DestinationOptions,
    direction: NoteDirection,
    date_from: date,
    date_to: date,
) -> StoredFileResult:
    """Validate locally and publish atomically without overwriting different data."""
    normalized_extension = extension.casefold().lstrip(".")
    if normalized_extension not in {"xml", "pdf"}:
        raise ValueError("O formato deve ser XML ou PDF.")
    validator = validate_xml_file if normalized_extension == "xml" else validate_pdf_file
    validation = validator(source)
    quarantine_root = options.root / ".quarantine"
    if not validation.valid:
        quarantined = quarantine_file(source, quarantine_root)
        return StoredFileResult(
            FileStatus.INVALID,
            None,
            None,
            validation,
            quarantine_path=quarantined,
        )

    content_hash = sha256_file(source)
    final_directory = operation_format_directory(
        options,
        direction=direction,
        date_from=date_from,
        date_to=date_to,
        extension=normalized_extension,
    )
    base_name = build_note_base_name(
        issue_date=note.issue_date,
        note_number=note.note_number,
        issuer_cnpj=note.issuer_cnpj,
        cancelled=note.is_cancelled,
        fallback_identity=note.portal_id or note.portal_key or note.row_signature,
    )
    candidate = final_directory / build_note_file_name(base_name, normalized_extension)

    if candidate.exists():
        existing_validation = validator(candidate)
        if existing_validation.valid:
            existing_hash = sha256_file(candidate)
            if existing_hash == content_hash:
                source.unlink(missing_ok=True)
                return StoredFileResult(
                    FileStatus.ALREADY_EXISTS,
                    candidate,
                    existing_hash,
                    existing_validation,
                )
            candidate = candidate.with_name(
                f"{candidate.stem}-{content_hash[:8]}{candidate.suffix}"
            )
            if candidate.exists() and validator(candidate).valid:
                existing_hash = sha256_file(candidate)
                if existing_hash == content_hash:
                    source.unlink(missing_ok=True)
                    return StoredFileResult(
                        FileStatus.ALREADY_EXISTS,
                        candidate,
                        existing_hash,
                        validator(candidate),
                    )
        else:
            quarantine_file(candidate, quarantine_root)

    partial = candidate.with_name(f".{candidate.name}.{uuid.uuid4().hex}.part")
    try:
        with source.open("rb") as reader, partial.open("xb") as writer:
            shutil.copyfileobj(reader, writer, length=1024 * 1024)
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(partial, candidate)
        source.unlink(missing_ok=True)
    finally:
        partial.unlink(missing_ok=True)
    return StoredFileResult(FileStatus.DOWNLOADED, candidate, content_hash, validation)

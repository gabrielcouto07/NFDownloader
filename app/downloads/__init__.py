"""Local destination, naming and file validation services."""

from app.downloads.destination import DestinationValidation, validate_writable_destination
from app.downloads.naming import build_note_base_name, build_note_file_name
from app.downloads.storage import (
    StoredFileResult,
    cleanup_operation_temp,
    operation_format_directory,
    prepare_operation_temp,
    sha256_file,
    store_validated_download,
)
from app.downloads.validator import (
    FileValidation,
    validate_pdf_bytes,
    validate_pdf_file,
    validate_xml_bytes,
    validate_xml_file,
)

__all__ = [
    "DestinationValidation",
    "FileValidation",
    "StoredFileResult",
    "build_note_base_name",
    "build_note_file_name",
    "cleanup_operation_temp",
    "operation_format_directory",
    "prepare_operation_temp",
    "sha256_file",
    "store_validated_download",
    "validate_pdf_bytes",
    "validate_pdf_file",
    "validate_writable_destination",
    "validate_xml_bytes",
    "validate_xml_file",
]

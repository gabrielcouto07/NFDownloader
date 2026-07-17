"""Deterministic Windows-safe names shared by XML and PDF."""

from __future__ import annotations

import hashlib
import re
from datetime import date


INVALID_WINDOWS_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}


def sanitize_component(value: str, *, max_length: int = 80) -> str:
    cleaned = INVALID_WINDOWS_CHARS.sub("-", str(value or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .-")
    if not cleaned:
        cleaned = "NAO-INFORMADO"
    if cleaned.upper() in RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    if len(cleaned) > max_length:
        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:8]
        cleaned = f"{cleaned[: max_length - 9].rstrip()}-{digest}"
    return cleaned.rstrip(" .")


def build_note_base_name(
    *,
    issue_date: date | None,
    note_number: str | None,
    issuer_cnpj: str | None,
    cancelled: bool = False,
    fallback_identity: str | None = None,
) -> str:
    date_part = issue_date.isoformat() if issue_date else "SEM-DATA"
    if note_number:
        number_part = sanitize_component(note_number, max_length=50)
    else:
        digest = hashlib.sha256(
            str(fallback_identity or "SEM-NUMERO").encode("utf-8")
        ).hexdigest()[:8]
        number_part = f"SEM-NUMERO-{digest}"
    cnpj_part = sanitize_component(issuer_cnpj or "SEM-CNPJ", max_length=30)
    prefix = "NFSE-CANCELADA" if cancelled else "NFSE"
    return sanitize_component(
        f"{prefix}-{date_part}-{number_part}-{cnpj_part}",
        max_length=180,
    )


def build_note_file_name(base_name: str, extension: str) -> str:
    normalized_extension = extension.lower().lstrip(".")
    if normalized_extension not in {"xml", "pdf"}:
        raise ValueError("A extensão deve ser XML ou PDF.")
    return f"{sanitize_component(base_name, max_length=180)}.{normalized_extension}"

"""Pure parsers for values rendered by the national NFS-e portal."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation


def normalize_text(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = unicodedata.normalize("NFKC", str(value))
    normalized = " ".join(normalized.replace("\xa0", " ").split()).strip()
    return normalized or None


def parse_portal_datetime(value: str | None) -> datetime | None:
    text = normalize_text(value)
    if not text:
        return None
    for pattern in (
        "%d/%m/%Y %H:%M",
        "%d/%m/%y %H:%M",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%y %H:%M:%S",
    ):
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            continue
    return None


def parse_portal_date(value: str | None) -> date | None:
    text = normalize_text(value)
    if not text:
        return None
    parsed_datetime = parse_portal_datetime(text)
    if parsed_datetime is not None:
        return parsed_datetime.date()
    for pattern in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None


def parse_cnpj_from_text(value: str | None) -> tuple[str | None, str | None]:
    text = normalize_text(value)
    if not text:
        return None, None
    match = re.search(r"(?<!\d)(\d{2}[.\s]?\d{3}[.\s]?\d{3}[/\s]?\d{4}[-\s]?\d{2})(?!\d)", text)
    if not match:
        return None, text
    cnpj = re.sub(r"\D", "", match.group(1))
    remainder = text[match.end() :].lstrip(" -–—:")
    return cnpj or None, remainder or None


def parse_currency_br(value: str | None) -> Decimal | None:
    text = normalize_text(value)
    if not text:
        return None
    negative = text.startswith("(") and text.endswith(")") or text.startswith("-")
    cleaned = re.sub(r"[^0-9,.]", "", text)
    if not cleaned:
        return None
    if "," in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    try:
        result = Decimal(cleaned)
    except InvalidOperation:
        return None
    return -result if negative else result


def parse_competence(value: str | None) -> str | None:
    text = normalize_text(value)
    if not text:
        return None
    match = re.search(r"(?<!\d)(0?[1-9]|1[0-2])\s*/\s*(\d{4})(?!\d)", text)
    if not match:
        return text
    return f"{int(match.group(1)):02d}/{match.group(2)}"


def parse_situation(value: str | None) -> tuple[str | None, bool]:
    text = normalize_text(value)
    if not text:
        return None, False
    folded = text.casefold()
    cancelled = "cancel" in folded or "anulad" in folded
    return text, cancelled

"""
Small shared constants for document families and simple UI filters.
"""

from __future__ import annotations


NFSE_QUERY_TYPE_OPTIONS = [
    {"value": "recebidas", "label": "Recebidas"},
    {"value": "emitidas", "label": "Emitidas"},
]

NFSE_QUERY_TYPE_VALUES = {option["value"] for option in NFSE_QUERY_TYPE_OPTIONS}
MAX_NFSE_PERIOD_DAYS = 30


DOCUMENT_FAMILY_OPTIONS = [
    {"value": "TODOS", "label": "Todos"},
    {"value": "NFE", "label": "NF-e"},
    {"value": "NFSE", "label": "NFS-e"},
    {"value": "CTE", "label": "CT-e"},
    {"value": "MDFE", "label": "MDF-e"},
]

DOCUMENT_FAMILY_VALUES = {option["value"] for option in DOCUMENT_FAMILY_OPTIONS}
REAL_IMPLEMENTED_DOCUMENT_FAMILIES = {"NFE"}

SIMPLE_STATUS_OPTIONS = [
    {"value": "todas", "label": "Todas"},
    {"value": "emitida", "label": "Emitidas"},
    {"value": "recebida", "label": "Recebidas"},
    {"value": "autorizada", "label": "Autorizadas"},
    {"value": "cancelada", "label": "Canceladas"},
    {"value": "evento", "label": "Eventos"},
]

SIMPLE_STATUS_VALUES = {option["value"] for option in SIMPLE_STATUS_OPTIONS}


def normalize_document_family(value: str | None) -> str:
    candidate = (value or "TODOS").strip().upper()
    return candidate if candidate in DOCUMENT_FAMILY_VALUES else "TODOS"


def normalize_simple_status(value: str | None) -> str:
    candidate = (value or "todas").strip().lower()
    return candidate if candidate in SIMPLE_STATUS_VALUES else "todas"


def normalize_nfse_query_type(value: str | None) -> str:
    candidate = (value or "recebidas").strip().lower()
    if candidate in {"recebida", "recebidas"}:
        return "recebidas"
    if candidate in {"emitida", "emitidas"}:
        return "emitidas"
    return "recebidas"

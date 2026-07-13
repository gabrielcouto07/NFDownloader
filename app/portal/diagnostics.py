"""Create a data-free checklist for accompanied selector discovery."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.portal.selectors import INSPECTION_TARGETS


FUNCTIONAL_TEXT_TERMS = (
    "nota",
    "recebid",
    "emitid",
    "data",
    "filtrar",
    "pesquisar",
    "competência",
    "competencia",
    "emitente",
    "cnpj",
    "valor",
    "situação",
    "situacao",
    "xml",
    "pdf",
    "próxima",
    "proxima",
    "anterior",
    "entrar",
    "sair",
    "sessão",
    "sessao",
    "verificação",
    "verificacao",
)
SENSITIVE_VALUE_PATTERN = re.compile(
    r"(?:[\w.+-]+@[\w.-]+)|(?:\d[\d.\-/]{5,}\d)|(?:[?&][^\s=]+=)",
    re.IGNORECASE,
)
COLLECT_CONTROLS_SCRIPT = """
() => Array.from(document.querySelectorAll(
  'button,a,input,select,textarea,label,th,[role],[data-testid]'
)).slice(0, 500).map((element) => ({
  tag: element.tagName.toLowerCase(),
  role: element.getAttribute('role'),
  type: element.getAttribute('type'),
  id: element.getAttribute('id'),
  name: element.getAttribute('name'),
  placeholder: element.getAttribute('placeholder'),
  aria_label: element.getAttribute('aria-label'),
  test_id: element.getAttribute('data-testid'),
  text: (element.innerText || element.textContent || '').trim()
}))
"""


def write_inspection_checklist(directory: Path) -> Path:
    """Write target metadata only; never serialize page content or session state."""
    directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = directory / f"inspection_checklist_{timestamp}.json"
    payload = {
        "created_at": timestamp,
        "contains_page_data": False,
        "targets": [
            {
                "name": target.name,
                "page": target.page,
                "purpose": target.purpose,
                "primary_strategy": None,
                "safe_fallback": None,
                "last_validated_on": None,
                "required": target.required,
            }
            for target in INSPECTION_TARGETS
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def sanitize_structural_value(value: Any, *, functional_text: bool = False) -> str | None:
    """Keep selector-like metadata while dropping likely fiscal or personal values."""
    if value is None:
        return None
    normalized = " ".join(str(value).split()).strip()
    if not normalized or len(normalized) > 120 or SENSITIVE_VALUE_PATTERN.search(normalized):
        return None
    if functional_text and not any(term in normalized.lower() for term in FUNCTIONAL_TEXT_TERMS):
        return None
    return normalized


def write_safe_runtime_inventory(
    page: Any,
    directory: Path,
    *,
    observed_hosts: tuple[str, ...],
) -> Path:
    """Collect controls and headers without values, table rows, HTML or full URLs."""
    directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    entries: list[dict[str, str]] = []
    seen: set[tuple[tuple[str, str], ...]] = set()

    for frame in page.frames:
        host = (urlsplit(str(frame.url)).hostname or "").lower().rstrip(".")
        try:
            raw_entries = frame.evaluate(COLLECT_CONTROLS_SCRIPT)
        except Exception:
            continue
        for raw in raw_entries or []:
            candidate = {
                "host": host,
                "tag": sanitize_structural_value(raw.get("tag")) or "unknown",
                "role": sanitize_structural_value(raw.get("role")),
                "type": sanitize_structural_value(raw.get("type")),
                "id": sanitize_structural_value(raw.get("id")),
                "name": sanitize_structural_value(raw.get("name")),
                "placeholder": sanitize_structural_value(raw.get("placeholder")),
                "aria_label": sanitize_structural_value(raw.get("aria_label")),
                "test_id": sanitize_structural_value(raw.get("test_id")),
                "functional_text": sanitize_structural_value(
                    raw.get("text"), functional_text=True
                ),
            }
            sanitized = {key: value for key, value in candidate.items() if value}
            if len(sanitized) <= 2:
                continue
            identity = tuple(sorted(sanitized.items()))
            if identity in seen:
                continue
            seen.add(identity)
            entries.append(sanitized)

    payload = {
        "created_at": timestamp,
        "contains_page_values": False,
        "contains_table_rows": False,
        "contains_full_urls": False,
        "observed_hosts": sorted(set(observed_hosts)),
        "elements": entries,
    }
    path = directory / f"safe_runtime_inventory_{timestamp}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path

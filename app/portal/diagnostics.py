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
  href: element.getAttribute('href'),
  text: (element.innerText || element.textContent || '').trim()
}))
"""
COLLECT_TABLE_STRUCTURE_SCRIPT = """
() => Array.from(document.querySelectorAll('table')).map((table, index) => ({
  index,
  id: table.getAttribute('id'),
  role: table.getAttribute('role'),
  test_id: table.getAttribute('data-testid'),
  headers: Array.from(table.querySelectorAll('thead th, tr th')).map(
    (cell) => (cell.innerText || cell.textContent || '').trim()
  ).slice(0, 40),
  body_row_count: table.querySelectorAll('tbody tr').length,
  first_row_cells: Array.from(table.querySelector('tbody tr')?.querySelectorAll('th, td') || [])
    .map((cell) => ({
      tag: cell.tagName.toLowerCase(),
      id: cell.getAttribute('id'),
      headers: cell.getAttribute('headers'),
      data_label: cell.getAttribute('data-label'),
      role: cell.getAttribute('role'),
      link_count: cell.querySelectorAll('a').length,
      button_count: cell.querySelectorAll('button').length,
      links: Array.from(cell.querySelectorAll('a')).slice(0, 5).map((link) => ({
        text: (link.innerText || link.textContent || '').trim(),
        id: link.getAttribute('id'),
        aria_label: link.getAttribute('aria-label'),
        href: link.getAttribute('href')
      }))
    })).slice(0, 40),
  has_pager: Boolean(table.parentElement && table.parentElement.querySelector(
    '.pagination, [aria-label="Próxima"], [aria-label="Next"]'
  ))
}))
"""
COLLECT_DOM_COUNTS_SCRIPT = """
() => ({
  table_count: document.getElementsByTagName('table').length,
  tr_count: document.getElementsByTagName('tr').length,
  th_count: document.getElementsByTagName('th').length,
  role_table_count: document.querySelectorAll('[role="table"]').length,
  role_row_count: document.querySelectorAll('[role="row"]').length
})
"""
COLLECT_PAGER_SCRIPT = """
() => Array.from(document.querySelectorAll(
  '.pagination, [class*="pagination"], [aria-label="Paginação"]'
)).map((pager, index) => ({
  index,
  class_name: pager.getAttribute('class'),
  controls: Array.from(pager.querySelectorAll(
    'a, button, input'
  )).slice(-20).map((element) => ({
    tag: element.tagName.toLowerCase(),
    id: element.getAttribute('id'),
    name: element.getAttribute('name'),
    role: element.getAttribute('role'),
    aria_label: element.getAttribute('aria-label'),
    title: element.getAttribute('title'),
    href: element.getAttribute('href'),
    disabled: element.hasAttribute('disabled') || element.getAttribute('aria-disabled'),
    text: (element.innerText || element.textContent || '').trim()
  }))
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


def sanitize_href_path(value: Any) -> str | None:
    """Keep only a relative/official path from a link; drop query and fragment."""
    if value is None:
        return None
    parsed = urlsplit(str(value))
    if parsed.scheme and parsed.netloc and parsed.hostname:
        host = parsed.hostname.lower().rstrip(".")
        if host not in {"www.nfse.gov.br", "nfse.gov.br"}:
            return None
    path = parsed.path or "/"
    if not path.startswith("/"):
        return None
    return sanitize_structural_value(path)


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
    tables: list[dict[str, Any]] = []
    dom_counts: list[dict[str, Any]] = []
    pager_controls: list[dict[str, Any]] = []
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
                "href_path": sanitize_href_path(raw.get("href")),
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
        try:
            raw_tables = frame.evaluate(COLLECT_TABLE_STRUCTURE_SCRIPT)
        except Exception:
            raw_tables = []
        for raw_table in raw_tables or []:
            if not isinstance(raw_table, dict) or "headers" not in raw_table:
                continue
            headers = [
                sanitized_header
                for header in raw_table.get("headers", [])
                if (sanitized_header := sanitize_structural_value(
                    header, functional_text=True
                ))
            ]
            first_row_cells = []
            for raw_cell in raw_table.get("first_row_cells", []):
                if not isinstance(raw_cell, dict):
                    continue
                links = []
                for raw_link in raw_cell.get("links", []):
                    if not isinstance(raw_link, dict):
                        continue
                    link = {
                        "functional_text": sanitize_structural_value(
                            raw_link.get("text"), functional_text=True
                        ),
                        "id": sanitize_structural_value(raw_link.get("id")),
                        "aria_label": sanitize_structural_value(raw_link.get("aria_label")),
                        "href_path": sanitize_href_path(raw_link.get("href")),
                    }
                    links.append({key: value for key, value in link.items() if value})
                cell = {
                    "tag": sanitize_structural_value(raw_cell.get("tag")),
                    "id": sanitize_structural_value(raw_cell.get("id")),
                    "headers": sanitize_structural_value(raw_cell.get("headers")),
                    "data_label": sanitize_structural_value(raw_cell.get("data_label")),
                    "role": sanitize_structural_value(raw_cell.get("role")),
                    "link_count": int(raw_cell.get("link_count", 0)),
                    "button_count": int(raw_cell.get("button_count", 0)),
                    "links": links,
                }
                first_row_cells.append(cell)
            tables.append(
                {
                    "frame_host": host,
                    "index": int(raw_table.get("index", 0)),
                    "id": sanitize_structural_value(raw_table.get("id")),
                    "role": sanitize_structural_value(raw_table.get("role")),
                    "test_id": sanitize_structural_value(raw_table.get("test_id")),
                    "headers": headers,
                    "body_row_count": int(raw_table.get("body_row_count", 0)),
                    "has_pager": bool(raw_table.get("has_pager", False)),
                    "first_row_cells": first_row_cells,
                }
            )
        try:
            raw_counts = frame.evaluate(COLLECT_DOM_COUNTS_SCRIPT)
        except Exception:
            raw_counts = None
        if isinstance(raw_counts, dict):
            dom_counts.append(
                {
                    "frame_host": host,
                    **{
                        key: int(value or 0)
                        for key, value in raw_counts.items()
                        if key in {
                            "table_count",
                            "tr_count",
                            "th_count",
                            "role_table_count",
                            "role_row_count",
                        }
                    },
                }
            )
        try:
            raw_pagers = frame.evaluate(COLLECT_PAGER_SCRIPT)
        except Exception:
            raw_pagers = []
        for raw_pager in raw_pagers or []:
            controls = []
            for raw_control in raw_pager.get("controls", []):
                if not isinstance(raw_control, dict):
                    continue
                control = {
                    "tag": sanitize_structural_value(raw_control.get("tag")),
                    "id": sanitize_structural_value(raw_control.get("id")),
                    "name": sanitize_structural_value(raw_control.get("name")),
                    "role": sanitize_structural_value(raw_control.get("role")),
                    "aria_label": sanitize_structural_value(raw_control.get("aria_label")),
                    "title": sanitize_structural_value(raw_control.get("title")),
                    "href_path": sanitize_href_path(raw_control.get("href")),
                    "disabled": sanitize_structural_value(raw_control.get("disabled")),
                    "functional_text": sanitize_structural_value(
                        raw_control.get("text"), functional_text=True
                    ),
                }
                controls.append({key: value for key, value in control.items() if value})
            pager_controls.append(
                {
                    "frame_host": host,
                    "index": int(raw_pager.get("index", 0)),
                    "class_name": sanitize_structural_value(raw_pager.get("class_name")),
                    "controls": controls,
                }
            )

    payload = {
        "created_at": timestamp,
        "contains_page_values": False,
        "contains_table_rows": False,
        "contains_full_urls": False,
        "observed_hosts": sorted(set(observed_hosts)),
        "elements": entries,
        "tables": tables,
        "dom_counts": dom_counts,
        "pager_controls": pager_controls,
    }
    path = directory / f"safe_runtime_inventory_{timestamp}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path

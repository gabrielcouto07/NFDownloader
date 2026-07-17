"""Shared filter, stable table extraction and pagination for notes pages."""

from __future__ import annotations

import hashlib
import logging
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from app.domain.note import PortalNote
from app.domain.operation import QueryFilters
from app.portal.models import PortalBrowserConfig, ResultTableState
from app.portal.parsers import (
    normalize_text,
    parse_cnpj_from_text,
    parse_competence,
    parse_currency_br,
    parse_portal_date,
    parse_portal_datetime,
    parse_situation,
)
from app.portal.query_errors import (
    QueryCancelled,
    QueryCaptchaRequired,
    QueryLayoutChanged,
    QuerySessionExpired,
    QueryTimeout,
)
from app.portal.selectors import RECEIVED_NOTES_PATH
from app.portal.state_detector import CAPTCHA_MARKERS, SESSION_EXPIRED_MARKERS


logger = logging.getLogger(__name__)

_LOADING_SELECTORS = (
    '[aria-busy="true"]',
    ".loading",
    ".loader",
    ".spinner",
    ".spinner-border",
)
_EMPTY_TEXT_RE = re.compile(
    r"nenhum|não foram encontrad|nao foram encontrad|sem resultado|vazio",
    re.IGNORECASE,
)
_NEXT_TEXT_RE = re.compile(r"próxima|proxima|seguinte|next|›|»|>", re.IGNORECASE)
_HEADER_TEXT_RE = re.compile(
    r"^(?:geração|geracao|emitida por|emitente|competência|competencia|"
    r"preço serviço|preco servico|valor|situação|situacao|ações|acoes)$",
    re.IGNORECASE,
)
_VISUAL_COUNT_PATTERNS = (
    re.compile(r"\bde\s+(\d+)\s+(?:registro|resultado|nota)", re.IGNORECASE),
    re.compile(r"\btotal\s*:?\s*(\d+)\b", re.IGNORECASE),
    re.compile(r"\b(\d+)\s+(?:registro|resultado|nota)s?\b", re.IGNORECASE),
)
_IDENTIFIER_QUERY_KEYS = {
    "id",
    "codigo",
    "código",
    "chave",
    "key",
    "nota",
    "nfse",
    "numero",
    "número",
}
_IDENTIFIER_ATTRIBUTES = (
    "data-id",
    "data-chave",
    "data-key",
    "data-nfse",
    "data-nota",
    "data-numero",
    "data-number",
    "id",
)
_ACTION_ATTRIBUTES = (*_IDENTIFIER_ATTRIBUTES, "href", "onclick", "formaction")
_GENERIC_ACTION_VALUES = {
    "#",
    "/",
    "javascript:void(0)",
    "javascript:void(0);",
    "javascript:;",
    "void(0)",
}
_COLUMN_ALIASES = {
    "generated": (
        "geração",
        "geracao",
        "gerada em",
        "data de geração",
        "data de geracao",
    ),
    "issued": (
        "emissão",
        "emissao",
        "emitida em",
        "data de emissão",
        "data de emissao",
    ),
    "issuer": ("emitida por", "emitente", "prestador"),
    "number": ("número", "numero", "nfs-e", "nfse"),
    "competence": ("competência", "competencia"),
    "value": ("preço serviço", "preco servico", "valor", "valor do serviço"),
    "situation": ("situação", "situacao", "status"),
}
_TABLE_SNAPSHOT_SCRIPT = r"""
async (table) => {
  const digest = async (value) => {
    const bytes = new TextEncoder().encode(value);
    const hash = await crypto.subtle.digest('SHA-256', bytes);
    return Array.from(new Uint8Array(hash))
      .map((item) => item.toString(16).padStart(2, '0')).join('').slice(0, 24);
  };
  const rows = Array.from(table.querySelectorAll('tbody tr'));
  const snapshots = await Promise.all(rows.map(async (row) => {
    const cells = Array.from(row.querySelectorAll('th,td'))
      .map((cell) => (cell.innerText || cell.textContent || '').replace(/\s+/g, ' ').trim());
    const actions = Array.from(row.querySelectorAll(
      'a,button,[data-id],[data-chave],[data-key],[data-nfse]'
    )).flatMap((action) => [
      'data-id', 'data-chave', 'data-key', 'data-nfse', 'data-nota',
      'data-numero', 'data-number', 'id', 'href', 'onclick', 'formaction'
    ].map((name) => {
      const value = action.getAttribute(name);
      return value ? `${name}=${value}` : null;
    }).filter(Boolean));
    return {
      visible: Boolean(row.getClientRects().length && getComputedStyle(row).visibility !== 'hidden'),
      signature: await digest(JSON.stringify({cells, actions}))
    };
  }));
  return {
    tbody_count: table.querySelectorAll('tbody').length,
    rows: snapshots
  };
}
"""
_TABLE_ROWS_SCRIPT = r"""
(table) => {
  const attributeNames = [
    'data-id', 'data-chave', 'data-key', 'data-nfse', 'data-nota',
    'data-numero', 'data-number', 'id', 'href', 'onclick', 'formaction'
  ];
  const readAttributes = (element) => Object.fromEntries(
    attributeNames.map((name) => [name, element.getAttribute(name)])
      .filter((entry) => Boolean(entry[1]))
  );
  return {
    headers: Array.from(table.querySelectorAll('thead th'))
      .map((cell) => (cell.innerText || cell.textContent || '').replace(/\s+/g, ' ').trim()),
    rows: Array.from(table.querySelectorAll('tbody tr')).map((row) => {
      const actions = Array.from(row.querySelectorAll(
        'a,button,[data-id],[data-chave],[data-key],[data-nfse]'
      ));
      const actionTexts = actions.map(
        (action) => (action.innerText || action.textContent || '').replace(/\s+/g, ' ').trim()
      );
      return {
        visible: Boolean(row.getClientRects().length && getComputedStyle(row).visibility !== 'hidden'),
        cells: Array.from(row.querySelectorAll('th,td'))
          .map((cell) => (cell.innerText || cell.textContent || '').replace(/\s+/g, ' ').trim()),
        attributes: readAttributes(row),
        actions: actions.map((action) => ({
          tag: action.tagName.toLowerCase(),
          attributes: readAttributes(action)
        })),
        xml_available: actionTexts.includes('Download XML'),
        pdf_available: actionTexts.some((text) => {
          const normalized = text.toLocaleLowerCase('pt-BR');
          return normalized.includes('pdf') || normalized.includes('danfse');
        })
      };
    })
  };
}
"""


class _MemoryElement:
    """Locator-like adapter over one row element already read from the DOM."""

    def __init__(self, attributes: dict[str, Any] | None = None) -> None:
        self.attributes = attributes or {}

    def get_attribute(self, name: str) -> Any:
        return self.attributes.get(name)


class _MemoryLocator:
    def __init__(self, elements: list[Any] | None = None, *, texts: list[str] | None = None) -> None:
        self.elements = elements or []
        self.texts = texts

    @property
    def first(self) -> Any:
        return self.nth(0)

    def count(self) -> int:
        return len(self.texts) if self.texts is not None else len(self.elements)

    def nth(self, index: int) -> Any:
        return self.elements[index]

    def all_inner_texts(self) -> list[str]:
        return list(self.texts or [])


class _MemoryRow:
    def __init__(self, raw: dict[str, Any]) -> None:
        self.raw = raw
        self._actions = [
            (
                str(action.get("tag", "")),
                _MemoryElement(
                    action.get("attributes")
                    if isinstance(action.get("attributes"), dict)
                    else {}
                ),
            )
            for action in raw.get("actions", [])
            if isinstance(action, dict)
        ]

    def locator(self, selector: str) -> _MemoryLocator:
        if selector == "th,td":
            return _MemoryLocator(texts=[str(value) for value in self.raw.get("cells", [])])
        if selector == "a":
            return _MemoryLocator([element for tag, element in self._actions if tag == "a"])
        if selector == "a,button,[data-id],[data-chave],[data-key],[data-nfse]":
            return _MemoryLocator([element for _tag, element in self._actions])
        return _MemoryLocator()

    def get_attribute(self, name: str) -> Any:
        attributes = self.raw.get("attributes")
        return attributes.get(name) if isinstance(attributes, dict) else None

    def get_by_text(self, text: str, *, exact: bool = True) -> _MemoryLocator:
        del exact
        available = (
            bool(self.raw.get("xml_available"))
            if text == "Download XML"
            else bool(self.raw.get("pdf_available"))
            if text == "Download PDF"
            else False
        )
        return _MemoryLocator([_MemoryElement()] if available else [])

    def is_visible(self) -> bool:
        return bool(self.raw.get("visible", True))


class BaseNotesPage:
    route_path = RECEIVED_NOTES_PATH
    menu_label = "NFS-e Recebidas"
    direction_name = "recebidas"

    def __init__(
        self,
        page: Any,
        config: PortalBrowserConfig,
        *,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        self.page = page
        self.config = config
        self.cancelled = cancelled or (lambda: False)

    def is_current(self) -> bool:
        path = urlsplit(str(self.page.url)).path.rstrip("/") or "/"
        return path.casefold() == self.route_path.rstrip("/").casefold()

    def navigate(self, on_status: Callable[[str], None] | None = None) -> None:
        self._check_cancelled()
        if not self.is_current():
            if on_status:
                on_status(f"Abrindo NFS-e {self.direction_name}...")
            link = self._menu_link()
            if link.count() == 0:
                raise QueryLayoutChanged(
                    f"Menu NFS-e {self.direction_name} não foi encontrado."
                )
            link.first.click()
            try:
                self.page.wait_for_url(
                    lambda url: urlsplit(str(url)).path.rstrip("/").casefold()
                    == self.route_path.rstrip("/").casefold(),
                    timeout=self.config.page_timeout_seconds * 1_000,
                )
            except Exception as exc:
                raise QueryLayoutChanged(
                    f"A página NFS-e {self.direction_name} não foi confirmada."
                ) from exc
        self._confirm_page()

    def apply_filters(
        self,
        filters: QueryFilters,
        on_status: Callable[[str], None] | None = None,
    ) -> ResultTableState:
        filters.validate()
        self._check_cancelled()
        if on_status:
            on_status("Preenchendo Data Inicial...")
        date_from = filters.date_from.strftime("%d/%m/%Y")
        date_to = filters.date_to.strftime("%d/%m/%Y")
        start = self._date_locator("#datainicio", "[name=datainicio]")
        end = self._date_locator("#datafim", "[name=datafim]")
        if start.count() == 0 or end.count() == 0:
            raise QueryLayoutChanged("Os campos de período não foram encontrados.")
        start.first.fill(date_from)
        end.first.fill(date_to)
        if self._input_value(start) != date_from or self._input_value(end) != date_to:
            raise QueryLayoutChanged("O portal não confirmou as datas preenchidas.")
        if filters.search_text:
            search = self.page.locator('input[name="busca"]')
            if search.count() == 0:
                search = self.page.locator('input[placeholder*="Pesquisar" i]')
            if search.count() == 0:
                raise QueryLayoutChanged("O campo de pesquisa não foi encontrado.")
            search.first.fill(filters.search_text)
        if on_status:
            on_status("Aplicando filtro...")
        button = self._filter_button()
        if button.count() == 0:
            raise QueryLayoutChanged("O botão Filtrar não foi encontrado.")
        button.first.click()
        if on_status:
            on_status("Aguardando resultados do portal...")
        return self._wait_results()

    def wait_for_results_stable(self) -> ResultTableState:
        """Wait until loading finishes and the table has consecutive equal snapshots."""
        deadline = time.monotonic() + self.config.page_timeout_seconds
        loading = self.page.locator(",".join(_LOADING_SELECTORS))
        if loading.count():
            try:
                loading.first.wait_for(state="visible", timeout=1_000)
            except Exception:
                logger.debug("Indicador de loading não ficou visível na janela inicial.")
            try:
                loading.first.wait_for(
                    state="hidden",
                    timeout=self.config.page_timeout_seconds * 1_000,
                )
            except Exception as exc:
                raise QueryTimeout("O carregamento do portal não terminou.") from exc

        stable_reads = 0
        previous_key: tuple[Any, ...] | None = None
        latest = ResultTableState(0, False, True, False, False, False)
        while time.monotonic() < deadline:
            self._check_cancelled()
            latest = self._capture_result_state()
            if latest.captcha_required:
                return latest
            if latest.session_expired:
                return latest

            key = (
                latest.result_count,
                latest.no_results,
                latest.table_count,
                latest.tbody_count,
                latest.visible_count,
                latest.hidden_count,
                latest.visual_count,
                latest.signature,
            )
            ready = latest.loading_finished and (
                (latest.table_count > 0 and latest.result_count > 0)
                or latest.no_results
            )
            if ready and key == previous_key:
                stable_reads += 1
            elif ready:
                stable_reads = 1
            else:
                stable_reads = 0
            previous_key = key
            if stable_reads >= self.config.results_stable_reads:
                logger.info(
                    "Tabela estabilizada: tabelas=%s tbody=%s candidatas=%s "
                    "visíveis=%s ocultas=%s contador_visual=%s.",
                    latest.table_count,
                    latest.tbody_count,
                    latest.result_count,
                    latest.visible_count,
                    latest.hidden_count,
                    latest.visual_count if latest.visual_count is not None else "indisponível",
                )
                return latest
            self._wait_short()

        if latest.table_count == 0 and not latest.no_results:
            return replace(latest, layout_changed=True)
        raise QueryTimeout("A contagem da tabela não estabilizou dentro do tempo limite.")

    def collect_all(
        self,
        *,
        initial_state: ResultTableState | None = None,
        on_status: Callable[[str], None] | None = None,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> tuple[PortalNote, ...]:
        notes: list[PortalNote] = []
        identities: set[str] = set()
        page_signatures: set[tuple[str, ...]] = set()
        page_number = 1
        pending_state = initial_state
        while page_number <= self.config.max_pages:
            self._check_cancelled()
            state = pending_state or self.wait_for_results_stable()
            pending_state = None
            self._raise_for_result_state(state)
            if on_status:
                on_status(f"Lendo página {page_number}...")
            current = self._read_rows(page_number)
            signature = tuple(
                note.row_signature or self._note_identity(note) for note in current
            )
            if signature in page_signatures:
                raise QueryLayoutChanged(
                    "A paginação repetiu uma página já processada e foi interrompida."
                )
            page_signatures.add(signature)
            for note in current:
                identity = self._note_identity(note)
                if identity not in identities:
                    identities.add(identity)
                    notes.append(note)
                    if len(notes) > self.config.max_notes:
                        raise QueryTimeout("O limite seguro de notas foi atingido.")
            logger.info(
                "Página %s: linhas interpretadas=%s notas únicas acumuladas=%s.",
                page_number,
                len(current),
                len(notes),
            )
            if on_progress:
                on_progress(page_number, len(notes))
            pending_state = self.advance_to_next_page(state)
            if pending_state is None:
                break
            page_number += 1
        else:
            raise QueryTimeout("O limite seguro de páginas foi atingido.")
        return tuple(notes)

    def advance_to_next_page(
        self,
        current_state: ResultTableState | None = None,
    ) -> ResultTableState | None:
        """Advance once and return the already-stabilized next-page state."""
        self._check_cancelled()
        next_link = self._next_control()
        if next_link is None or self._is_disabled(next_link):
            return None
        state = current_state or self.wait_for_results_stable()
        before = state.signature
        if not before:
            before = tuple(
                note.row_signature or self._note_identity(note)
                for note in self._read_rows(1)
            )
        next_link.click()
        changed = self._wait_page_change(before)
        return changed or self.wait_for_results_stable()

    def _menu_link(self) -> Any:
        # The real portal renders a hidden mobile span with the same label.
        try:
            href_link = self.page.locator(f'a[href="{self.route_path}"]')
            if href_link.count():
                return href_link
        except Exception as exc:
            logger.debug("Falha ao localizar menu pelo href: %s", type(exc).__name__)
        try:
            link = self.page.get_by_role("link", name=self.menu_label, exact=True)
            if link.count():
                return link
        except Exception as exc:
            logger.debug("Falha ao localizar menu pelo papel: %s", type(exc).__name__)
        return self.page.get_by_text(self.menu_label, exact=True)

    def _confirm_page(self) -> None:
        try:
            timeout = self.config.page_timeout_seconds * 1_000
            self.page.wait_for_selector("#datainicio", timeout=timeout)
            self.page.wait_for_selector("#datafim", timeout=timeout)
            self.page.wait_for_selector("table", timeout=timeout)
        except Exception as exc:
            logger.debug("Espera estrutural inicial não concluída: %s", type(exc).__name__)
        start = self._date_locator("#datainicio", "[name=datainicio]")
        end = self._date_locator("#datafim", "[name=datafim]")
        table = self._table()
        if start.count() == 0 or end.count() == 0 or table.count() == 0:
            raise QueryLayoutChanged(
                f"A estrutura de NFS-e {self.direction_name} parece ter mudado."
            )

    def _date_locator(self, primary: str, fallback: str) -> Any:
        locator = self.page.locator(primary)
        return locator if locator.count() else self.page.locator(fallback)

    def _filter_button(self) -> Any:
        try:
            locator = self.page.get_by_role("button", name="Filtrar", exact=True)
            if locator.count():
                return locator
        except Exception as exc:
            logger.debug("Botão Filtrar sem papel acessível: %s", type(exc).__name__)
        return self.page.locator('button[type="submit"]').filter(has_text="Filtrar")

    def _table(self) -> Any:
        """Choose the result table by structure instead of unconditionally using `.first`."""
        tables = self.page.locator("table")
        best: Any | None = None
        best_score = -1
        for index in range(tables.count()):
            candidate = tables.nth(index)
            score = self._table_score(candidate)
            if score > best_score:
                best = candidate
                best_score = score
        if best is not None:
            return best
        return self.page.get_by_role("table").first

    def _table_score(self, table: Any) -> int:
        try:
            headers = [
                (normalize_text(value) or "").casefold()
                for value in table.locator("thead th, tr th").all_inner_texts()
            ]
            row_count = table.locator("tbody tr").count()
            score = sum(
                3
                for values in _COLUMN_ALIASES.values()
                if any(any(alias in header for alias in values) for header in headers)
            )
            if row_count:
                score += 2
            try:
                if table.is_visible():
                    score += 1
            except Exception:
                pass
            return score
        except Exception as exc:
            logger.debug("Tabela candidata não pôde ser pontuada: %s", type(exc).__name__)
            return 0

    def _wait_results(self) -> ResultTableState:
        state = self.wait_for_results_stable()
        self._raise_for_result_state(state)
        return state

    @staticmethod
    def _raise_for_result_state(state: ResultTableState) -> None:
        if state.captcha_required:
            raise QueryCaptchaRequired(
                "Resolva a verificação no navegador para continuar."
            )
        if state.session_expired:
            raise QuerySessionExpired("A sessão do portal expirou. Faça login novamente.")
        if state.layout_changed:
            raise QueryLayoutChanged("A tabela de resultados não foi encontrada.")

    def _capture_result_state(self) -> ResultTableState:
        captcha_required = self._visible_any_text(CAPTCHA_MARKERS)
        session_expired = self._visible_any_text(SESSION_EXPIRED_MARKERS)
        loading_finished = not self._any_visible(self.page.locator(",".join(_LOADING_SELECTORS)))
        all_tables = self.page.locator("table")
        table_count = all_tables.count()
        table = self._table()
        if table.count() == 0:
            return ResultTableState(
                0,
                self._empty_results_visible(),
                loading_finished,
                False,
                session_expired,
                captcha_required,
                table_count=table_count,
                visual_count=self._visual_result_count(),
            )
        snapshot = self._fast_table_snapshot(table)
        if snapshot is None:
            tbody_count = table.locator("tbody").count()
            rows = table.locator("tbody tr")
            visible_count = 0
            signatures: list[str] = []
            for index in range(rows.count()):
                row = rows.nth(index)
                try:
                    if row.is_visible():
                        visible_count += 1
                except Exception:
                    visible_count += 1
                signatures.append(self._row_signature(row))
            result_count = rows.count()
        else:
            tbody_count, visible_count, signatures = snapshot
            result_count = len(signatures)
        return ResultTableState(
            result_count=result_count,
            no_results=self._empty_results_visible(),
            loading_finished=loading_finished,
            layout_changed=False,
            session_expired=session_expired,
            captcha_required=captcha_required,
            table_count=table_count,
            tbody_count=tbody_count,
            visible_count=visible_count,
            hidden_count=max(0, result_count - visible_count),
            visual_count=self._visual_result_count(),
            signature=tuple(signatures),
        )

    @staticmethod
    def _fast_table_snapshot(table: Any) -> tuple[int, int, list[str]] | None:
        """Read only structural counts and SHA-256 row signatures in one browser call."""
        try:
            raw = table.evaluate(_TABLE_SNAPSHOT_SCRIPT)
        except Exception:
            return None
        if not isinstance(raw, dict) or not isinstance(raw.get("rows"), list):
            return None
        signatures: list[str] = []
        visible_count = 0
        for row in raw["rows"]:
            if not isinstance(row, dict) or not isinstance(row.get("signature"), str):
                return None
            signatures.append(row["signature"])
            if row.get("visible"):
                visible_count += 1
        return int(raw.get("tbody_count", 0)), visible_count, signatures

    def _read_rows(self, page_number: int) -> list[PortalNote]:
        # Recreate the table and row locators after every redraw/page change.
        table = self._table()
        if table.count() == 0:
            raise QueryLayoutChanged("A tabela de resultados não foi encontrada.")
        batch = self._fast_extract_rows(table)
        if batch is None:
            rows = table.locator("tbody tr")
            row_items = [rows.nth(index) for index in range(rows.count())]
            column_map = self._column_map(table)
        else:
            headers, raw_rows = batch
            row_items = [_MemoryRow(raw) for raw in raw_rows]
            column_map = self._column_map_from_headers(headers)
        result: list[PortalNote] = []
        discarded = 0
        for index, row in enumerate(row_items):
            self._check_cancelled()
            try:
                cells = [
                    normalize_text(value) or ""
                    for value in row.locator("th,td").all_inner_texts()
                ]
            except Exception as exc:
                discarded += 1
                logger.warning(
                    "Linha %s descartada: células ilegíveis (%s).",
                    index + 1,
                    type(exc).__name__,
                )
                continue
            if not self._is_note_row(cells):
                discarded += 1
                logger.info("Linha %s descartada: cabeçalho ou placeholder.", index + 1)
                continue
            try:
                note = self._row_to_note(
                    row,
                    cells,
                    page_number,
                    index,
                    column_map=column_map,
                )
                result.append(note)
                logger.debug(
                    "Linha %s interpretada: assinatura=%s.",
                    index + 1,
                    note.row_signature or "indisponível",
                )
            except Exception as exc:
                discarded += 1
                logger.warning(
                    "Linha %s descartada: não foi possível representar a nota (%s).",
                    index + 1,
                    type(exc).__name__,
                )
        result = self._drop_repeated_weak_portal_ids(result)
        logger.info("Tabela encontrada: %s", 1)
        logger.info("Linhas candidatas: %s", len(row_items))
        logger.info("Linhas interpretadas: %s", len(result))
        logger.info("Linhas descartadas: %s", discarded)
        return result

    @staticmethod
    def _fast_extract_rows(
        table: Any,
    ) -> tuple[list[str], list[dict[str, Any]]] | None:
        """Read a complete page in one Playwright call; values are never logged."""
        try:
            raw = table.evaluate(_TABLE_ROWS_SCRIPT)
        except Exception:
            return None
        if not isinstance(raw, dict):
            return None
        headers = raw.get("headers")
        rows = raw.get("rows")
        if not isinstance(headers, list) or not isinstance(rows, list):
            return None
        if not all(isinstance(row, dict) for row in rows):
            return None
        return [str(value) for value in headers], rows

    def _row_to_note(
        self,
        row: Any,
        cells: list[str],
        page_number: int,
        row_index: int,
        *,
        column_map: dict[str, int] | None = None,
    ) -> PortalNote:
        indexes = column_map or {}
        # Positional fallbacks are reserved for old fixtures/DOMs without headers.
        # Once headers exist, never reinterpret an unrelated column by position.
        legacy_layout = not indexes
        generated_text = self._cell(cells, indexes.get("generated", 0 if legacy_layout else None))
        issued_text = self._cell(cells, indexes.get("issued"))
        issuer_text = self._cell(cells, indexes.get("issuer", 1 if legacy_layout else None))
        number_text = self._cell(cells, indexes.get("number"))
        competence_text = self._cell(
            cells, indexes.get("competence", 2 if legacy_layout else None)
        )
        value_text = self._cell(cells, indexes.get("value", 3 if legacy_layout else None))
        situation_text = self._cell(
            cells, indexes.get("situation", 4 if legacy_layout else None)
        )

        generated = self._parse_field(
            "data de geração", parse_portal_datetime, generated_text
        )
        issue_date = self._parse_field("data de emissão", parse_portal_date, issued_text)
        if issue_date is None:
            issue_date = generated.date() if generated else self._parse_field(
                "data", parse_portal_date, generated_text
            )
        issuer_cnpj, issuer_name = parse_cnpj_from_text(issuer_text)
        competence = self._parse_field(
            "competência", parse_competence, competence_text, warn_on_none=False
        )
        value = self._parse_field("valor", parse_currency_br, value_text)
        situation, cancelled = parse_situation(situation_text)
        identity = self._extract_row_identity(row)
        note_number = normalize_text(number_text) or identity[3]
        row_signature = self._row_signature(row, cells=cells)
        xml_available = self._row_has_text(row, "Download XML")
        pdf_available = self._row_has_text(row, "Download PDF") or self._row_has_text(
            row, "DANFSe"
        )
        return PortalNote(
            portal_id=identity[0],
            portal_key=identity[1],
            detail_url=identity[2],
            row_signature=row_signature,
            note_number=note_number,
            generated_at=generated,
            issue_date=issue_date,
            issuer_name=issuer_name,
            issuer_cnpj=issuer_cnpj,
            competence=competence,
            service_value=value,
            situation=situation,
            is_cancelled=cancelled,
            source_page=page_number,
            row_index=row_index,
            visual_position=row_index + 1,
            xml_available=xml_available if xml_available else None,
            pdf_available=pdf_available if pdf_available else None,
        )

    def _extract_row_identity(
        self, row: Any
    ) -> tuple[str | None, str | None, str | None, str | None]:
        portal_id: str | None = None
        portal_key: str | None = None
        detail_url: str | None = None
        note_number: str | None = None
        action_parts: list[str] = []

        for attribute in _IDENTIFIER_ATTRIBUTES:
            value = self._safe_attribute(row, attribute)
            if not self._meaningful_identifier(value):
                continue
            if "chave" in attribute:
                portal_key = value
            elif "numero" in attribute or "number" in attribute:
                note_number = value
            elif portal_id is None:
                portal_id = f"{attribute}:{value}"

        elements = row.locator("a,button,[data-id],[data-chave],[data-key],[data-nfse]")
        if elements.count() == 0:
            # Preserve compatibility with narrow test doubles and older DOM wrappers.
            elements = row.locator("a")
        for index in range(elements.count()):
            element = elements.nth(index)
            for attribute in _ACTION_ATTRIBUTES:
                value = self._safe_attribute(element, attribute)
                if not value:
                    continue
                action_parts.append(f"{attribute}={value}")
                if attribute == "data-chave" and self._meaningful_identifier(value):
                    portal_key = portal_key or value
                elif attribute in {"data-numero", "data-number"} and self._meaningful_identifier(value):
                    note_number = note_number or value
                elif attribute.startswith("data-") and self._meaningful_identifier(value):
                    portal_id = portal_id or f"{attribute}:{value}"
                elif attribute in {"href", "formaction"}:
                    href_id, href_key, href_number = self._identity_from_href(value)
                    portal_id = portal_id or href_id
                    portal_key = portal_key or href_key
                    note_number = note_number or href_number
                    if self._meaningful_href(value) and detail_url is None:
                        detail_url = value

        if portal_id is None and action_parts:
            digest = hashlib.sha256("|".join(action_parts).encode("utf-8")).hexdigest()
            portal_id = f"action:{digest[:24]}"
        return portal_id, portal_key, detail_url, note_number

    def _identity_from_href(
        self, value: str
    ) -> tuple[str | None, str | None, str | None]:
        normalized = value.strip()
        if not self._meaningful_href(normalized):
            return None, None, None
        parsed = urlsplit(normalized)
        portal_id = None
        portal_key = None
        note_number = None
        for key, raw_value in parse_qsl(parsed.query, keep_blank_values=False):
            folded = key.casefold()
            if folded not in _IDENTIFIER_QUERY_KEYS or not self._meaningful_identifier(raw_value):
                continue
            if folded in {"chave", "key"}:
                portal_key = raw_value
            elif folded in {"numero", "número"}:
                note_number = raw_value
            else:
                portal_id = f"query:{key}:{raw_value}"
        if portal_id is None and (parsed.path or "").rstrip("/").casefold() not in {
            "",
            self.route_path.rstrip("/").casefold(),
        }:
            digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
            portal_id = f"href:{digest[:24]}"
        return portal_id, portal_key, note_number

    def _row_signature(self, row: Any, *, cells: list[str] | None = None) -> str:
        if cells is None:
            try:
                cells = [
                    normalize_text(value) or ""
                    for value in row.locator("th,td").all_inner_texts()
                ]
            except Exception:
                cells = []
        parts = [f"cell:{value}" for value in cells]
        try:
            actions = row.locator("a,button,[data-id],[data-chave],[data-key],[data-nfse]")
            if actions.count() == 0:
                actions = row.locator("a")
            for index in range(actions.count()):
                action = actions.nth(index)
                for attribute in _ACTION_ATTRIBUTES:
                    value = self._safe_attribute(action, attribute)
                    if value:
                        parts.append(f"action:{attribute}={value}")
        except Exception as exc:
            logger.debug("Ações da linha não puderam compor a assinatura: %s", type(exc).__name__)
        return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:24]

    @staticmethod
    def _drop_repeated_weak_portal_ids(notes: list[PortalNote]) -> list[PortalNote]:
        counts = Counter(note.portal_id for note in notes if note.portal_id)
        signatures: dict[str, set[str | None]] = {}
        for note in notes:
            if note.portal_id:
                signatures.setdefault(note.portal_id, set()).add(note.row_signature)
        weak = {
            portal_id
            for portal_id, count in counts.items()
            if count > 1 and len(signatures.get(portal_id, set())) > 1
        }
        if weak:
            logger.warning(
                "%s identificador(es) de ação repetidos foram rejeitados como identidade fiscal.",
                len(weak),
            )
        return [
            replace(note, portal_id=None) if note.portal_id in weak else note
            for note in notes
        ]

    def _column_map(self, table: Any) -> dict[str, int]:
        try:
            headers = table.locator("thead th").all_inner_texts()
        except Exception:
            return {}
        return self._column_map_from_headers(headers)

    @staticmethod
    def _column_map_from_headers(headers: list[Any]) -> dict[str, int]:
        normalized_headers = [
            (normalize_text(str(value)) or "").casefold() for value in headers
        ]
        result: dict[str, int] = {}
        for field, aliases in _COLUMN_ALIASES.items():
            for index, header in enumerate(normalized_headers):
                if any(alias in header for alias in aliases):
                    result[field] = index
                    break
        logger.info(
            "Colunas estruturais reconhecidas: %s.",
            ", ".join(sorted(result)) or "nenhuma",
        )
        return result

    @staticmethod
    def _is_note_row(cells: list[str]) -> bool:
        meaningful = [value for value in cells if normalize_text(value)]
        if not meaningful:
            return False
        joined = " ".join(meaningful)
        if _EMPTY_TEXT_RE.search(joined) and len(meaningful) <= 2:
            return False
        return not all(_HEADER_TEXT_RE.fullmatch(value.strip()) for value in meaningful)

    @staticmethod
    def _cell(cells: list[str], index: int | None) -> str | None:
        if index is None or index < 0 or index >= len(cells):
            return None
        return cells[index] or None

    @staticmethod
    def _parse_field(
        field_name: str,
        parser: Callable[[str | None], Any],
        value: str | None,
        *,
        warn_on_none: bool = True,
    ) -> Any:
        try:
            parsed = parser(value)
        except Exception as exc:
            logger.warning("Campo %s não pôde ser interpretado: %s.", field_name, type(exc).__name__)
            return None
        if warn_on_none and normalize_text(value) and parsed is None:
            logger.warning("Campo %s não pôde ser interpretado; a linha foi preservada.", field_name)
        return parsed

    @staticmethod
    def _safe_attribute(locator: Any, attribute: str) -> str | None:
        try:
            value = locator.get_attribute(attribute)
        except Exception:
            return None
        return normalize_text(str(value)) if value is not None else None

    @staticmethod
    def _meaningful_identifier(value: str | None) -> bool:
        if not value:
            return False
        folded = value.strip().casefold()
        return folded not in _GENERIC_ACTION_VALUES and folded not in {
            "link",
            "button",
            "download",
            "detalhes",
            "acoes",
            "ações",
        }

    def _meaningful_href(self, value: str | None) -> bool:
        if not value:
            return False
        folded = value.strip().casefold()
        if folded in _GENERIC_ACTION_VALUES or folded.startswith("javascript:void"):
            return False
        parsed = urlsplit(value)
        path = (parsed.path or "").rstrip("/").casefold()
        return bool(parsed.query or (path and path != self.route_path.rstrip("/").casefold()))

    @staticmethod
    def _row_has_text(row: Any, text: str) -> bool:
        try:
            return row.get_by_text(text, exact=True).count() > 0
        except Exception:
            return False

    def _next_control(self) -> Any | None:
        # On the observed Bootstrap pager, numbered links point to the same route
        # and the page number is carried by normal control behavior. The sibling
        # after the active item is therefore a stronger signal than href/text.
        for selector in (
            ".pagination li.active + li:not(.disabled) a",
            ".pagination li.active + li:not(.disabled) button",
            ".pagination .active + li:not(.disabled) a",
            ".pagination .active + li:not(.disabled) button",
            ".pagination .next:not(.disabled) a",
            ".pagination .next:not(.disabled) button",
            ".pagination [rel=next]",
            ".pagination [aria-label*=próxima i]",
            ".pagination [aria-label*=next i]",
        ):
            try:
                locator = self.page.locator(selector)
                if locator.count() and not self._is_disabled(locator.first):
                    return locator.first
            except Exception as exc:
                logger.debug("Controle próximo não localizado por %s: %s", selector, type(exc).__name__)

        for role in ("link", "button"):
            try:
                locator = self.page.get_by_role(role, name=_NEXT_TEXT_RE)
                for index in range(locator.count()):
                    candidate = locator.nth(index)
                    if not self._is_disabled(candidate):
                        return candidate
            except Exception as exc:
                logger.debug("Controle próximo sem papel %s: %s", role, type(exc).__name__)
        return None

    @staticmethod
    def _is_disabled(locator: Any) -> bool:
        candidates = [locator]
        try:
            candidates.append(locator.locator("xpath=.."))
        except Exception:
            pass
        for candidate in candidates:
            try:
                if candidate.is_disabled():
                    return True
            except Exception:
                pass
            for attribute in ("aria-disabled", "disabled", "class"):
                try:
                    value = candidate.get_attribute(attribute)
                except Exception:
                    value = None
                if attribute == "class" and value and "disabled" in value.casefold():
                    return True
                if attribute != "class" and value is not None and str(value).casefold() in {
                    "true",
                    "disabled",
                    "",
                }:
                    return True
        return False

    def _wait_page_change(self, before: tuple[str, ...]) -> ResultTableState:
        self._check_cancelled()
        deadline = time.monotonic() + self.config.page_timeout_seconds
        while time.monotonic() < deadline:
            self._check_cancelled()
            current = self._capture_result_state()
            self._raise_for_result_state(current)
            if current.signature and current.signature != before:
                stable = self.wait_for_results_stable()
                self._raise_for_result_state(stable)
                if stable.signature != before:
                    return stable
            self._wait_short()
        raise QueryTimeout("A próxima página não terminou de carregar.")

    def _visual_result_count(self) -> int | None:
        for selector in (
            ".dataTables_info",
            ".pagination-info",
            "[class*=resultado]",
            "[class*=total]",
        ):
            try:
                locator = self.page.locator(selector)
                for index in range(min(locator.count(), 10)):
                    text = normalize_text(locator.nth(index).inner_text()) or ""
                    for pattern in _VISUAL_COUNT_PATTERNS:
                        match = pattern.search(text)
                        if match:
                            return int(match.group(1))
            except Exception:
                continue
        return None

    def _empty_results_visible(self) -> bool:
        try:
            locator = self.page.get_by_text(_EMPTY_TEXT_RE)
            return self._any_visible(locator)
        except Exception:
            try:
                body_text = self.page.locator("body").inner_text()
            except Exception:
                return False
            return bool(_EMPTY_TEXT_RE.search(body_text))

    def _visible_any_text(self, texts: tuple[str, ...]) -> bool:
        for text in texts:
            try:
                if self._any_visible(self.page.get_by_text(text, exact=False)):
                    return True
            except Exception:
                continue
        return False

    @staticmethod
    def _any_visible(locator: Any) -> bool:
        try:
            return any(locator.nth(index).is_visible() for index in range(locator.count()))
        except Exception:
            return False

    def _wait_short(self) -> None:
        milliseconds = self.config.results_poll_interval_ms
        try:
            self.page.wait_for_timeout(milliseconds)
        except Exception:
            time.sleep(milliseconds / 1_000)

    def _check_cancelled(self) -> None:
        if self.cancelled():
            raise QueryCancelled("Consulta cancelada pelo operador.")

    @staticmethod
    def _input_value(locator: Any) -> str:
        try:
            return str(locator.first.input_value()).strip()
        except Exception:
            return str(locator.first.get_attribute("value") or "").strip()

    @staticmethod
    def _note_identity(note: PortalNote) -> str:
        if note.portal_id:
            return f"portal:{note.portal_id}"
        if note.portal_key:
            return f"key:{note.portal_key}"
        if note.detail_url:
            digest = hashlib.sha256(note.detail_url.encode("utf-8")).hexdigest()[:24]
            return f"detail:{digest}"
        if note.note_number and note.issuer_cnpj and (note.generated_at or note.issue_date):
            moment = note.generated_at.isoformat() if note.generated_at else note.issue_date.isoformat()
            return f"number:{note.note_number}|{note.issuer_cnpj}|{moment}"
        if note.row_signature:
            return f"row:{note.row_signature}"
        metadata = "|".join(
            str(value or "")
            for value in (
                note.note_number,
                note.generated_at,
                note.issue_date,
                note.issuer_name,
                note.issuer_cnpj,
                note.competence,
                note.service_value,
                note.situation,
            )
        )
        return "metadata:" + hashlib.sha256(metadata.encode("utf-8")).hexdigest()[:24]

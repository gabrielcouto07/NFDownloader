"""Shared filter, table and pagination behavior for notes pages."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from app.domain.note import PortalNote
from app.domain.operation import QueryFilters
from app.portal.models import PortalBrowserConfig
from app.portal.parsers import (
    normalize_text,
    parse_cnpj_from_text,
    parse_competence,
    parse_currency_br,
    parse_portal_date,
    parse_portal_datetime,
    parse_situation,
)
from app.portal.query_errors import QueryCancelled, QueryLayoutChanged, QueryTimeout
from app.portal.selectors import RECEIVED_NOTES_PATH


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
                    timeout=self.config.page_timeout_seconds * 1000,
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
    ) -> None:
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
                search = self.page.locator(
                    'input[placeholder*="Pesquisar" i]'
                )
            if search.count() == 0:
                raise QueryLayoutChanged("O campo de pesquisa não foi encontrado.")
            search.first.fill(filters.search_text)
        if on_status:
            on_status("Aplicando filtro...")
        button = self._filter_button()
        if button.count() == 0:
            raise QueryLayoutChanged("O botão Filtrar não foi encontrado.")
        button.first.click()
        self._wait_results()

    def collect_all(
        self,
        *,
        on_status: Callable[[str], None] | None = None,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> tuple[PortalNote, ...]:
        notes: list[PortalNote] = []
        identities: set[str] = set()
        page_signatures: set[tuple[str, ...]] = set()
        page_number = 1
        while page_number <= 100:
            self._check_cancelled()
            if on_status:
                on_status(f"Lendo página {page_number}...")
            current = self._read_rows(page_number)
            signature = tuple(self._note_identity(note) for note in current)
            if signature in page_signatures:
                break
            page_signatures.add(signature)
            for note in current:
                identity = self._note_identity(note)
                if identity not in identities:
                    identities.add(identity)
                    notes.append(note)
            if on_progress:
                on_progress(page_number, len(notes))
            next_link = self._next_control()
            if next_link is None or self._is_disabled(next_link):
                break
            before = signature
            next_link.click()
            self._wait_page_change(before)
            page_number += 1
        else:
            raise QueryTimeout("O limite seguro de páginas foi atingido.")
        return tuple(notes)

    def _menu_link(self) -> Any:
        # The real portal renders a hidden mobile ``span`` with the same
        # label. Prefer the observed stable href so Playwright never resolves
        # that hidden duplicate.
        try:
            href_link = self.page.locator(f'a[href="{self.route_path}"]')
            if href_link.count():
                return href_link
        except Exception:
            pass
        try:
            link = self.page.get_by_role("link", name=self.menu_label, exact=True)
            if link.count():
                return link
        except Exception:
            pass
        return self.page.get_by_text(self.menu_label, exact=True)

    def _confirm_page(self) -> None:
        start = self._date_locator("#datainicio", "[name=datainicio]")
        end = self._date_locator("#datafim", "[name=datafim]")
        table = self._table()
        # A route change can complete before the server-rendered controls are
        # attached. Give the page a bounded structural wait so navigation is
        # confirmed by the real controls, not by URL alone.
        try:
            timeout = self.config.page_timeout_seconds * 1000
            self.page.wait_for_selector("#datainicio", timeout=timeout)
            self.page.wait_for_selector("#datafim", timeout=timeout)
            self.page.wait_for_selector("table", timeout=timeout)
            start = self._date_locator("#datainicio", "[name=datainicio]")
            end = self._date_locator("#datafim", "[name=datafim]")
            table = self._table()
        except Exception:
            # Test doubles and portals that do not expose wait_for_selector
            # still receive the deterministic count-based validation below.
            pass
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
        except Exception:
            pass
        return self.page.locator('button[type="submit"]').filter(has_text="Filtrar")

    def _table(self) -> Any:
        table = self.page.locator("table")
        return table.first if table.count() else self.page.get_by_role("table").first

    def _wait_results(self) -> None:
        loading = self.page.locator(",".join(_LOADING_SELECTORS))
        try:
            if loading.count():
                try:
                    loading.first.wait_for(state="visible", timeout=1_000)
                except Exception:
                    pass
                try:
                    loading.first.wait_for(
                        state="hidden",
                        timeout=self.config.page_timeout_seconds * 1000,
                    )
                except Exception as exc:
                    raise QueryTimeout("O carregamento do portal não terminou.") from exc
            self.page.wait_for_function(
                """() => {
                    const table = document.querySelector('table');
                    const rows = table ? table.querySelectorAll('tbody tr').length : 0;
                    const body = (document.body.innerText || '').toLowerCase();
                    const empty = body.includes('nenhum') || body.includes('sem resultado') ||
                        body.includes('não foram encontradas') || body.includes('nao foram encontradas');
                    const table_ready = Boolean(table && table.offsetParent !== null && rows >= 0);
                    return Boolean(table_ready || empty);
                }""",
                timeout=self.config.page_timeout_seconds * 1000,
            )
        except QueryTimeout:
            raise
        except Exception as exc:
            raise QueryTimeout("O portal demorou mais que o esperado para responder.") from exc

    def _read_rows(self, page_number: int) -> list[PortalNote]:
        table = self._table()
        if table.count() == 0:
            raise QueryLayoutChanged("A tabela de resultados não foi encontrada.")
        rows = table.locator("tbody tr")
        result: list[PortalNote] = []
        for index in range(rows.count()):
            self._check_cancelled()
            row = rows.nth(index)
            cells = [normalize_text(value) or "" for value in row.locator("th,td").all_inner_texts()]
            if not any(cells):
                continue
            result.append(self._row_to_note(row, cells, page_number, index))
        return result

    def _row_to_note(
        self,
        row: Any,
        cells: list[str],
        page_number: int,
        row_index: int,
    ) -> PortalNote:
        generated = parse_portal_datetime(cells[0] if cells else None)
        issuer_text = cells[1] if len(cells) > 1 else None
        issuer_cnpj, issuer_name = parse_cnpj_from_text(issuer_text)
        competence = parse_competence(cells[2] if len(cells) > 2 else None)
        value = parse_currency_br(cells[3] if len(cells) > 3 else None)
        situation, cancelled = parse_situation(cells[4] if len(cells) > 4 else None)
        portal_id = self._row_portal_id(row)
        if portal_id is None:
            metadata = "|".join(cells)
            portal_id = hashlib.sha256(metadata.encode("utf-8")).hexdigest()[:20]
        xml_available = self._row_has_text(row, "Download XML")
        pdf_available = self._row_has_text(row, "Download PDF")
        return PortalNote(
            portal_id=portal_id,
            portal_key=portal_id,
            generated_at=generated,
            issue_date=generated.date() if generated else parse_portal_date(cells[0] if cells else None),
            issuer_name=issuer_name,
            issuer_cnpj=issuer_cnpj,
            competence=competence,
            service_value=value,
            situation=situation,
            is_cancelled=cancelled,
            source_page=page_number,
            row_index=row_index,
            xml_available=xml_available if xml_available else None,
            pdf_available=pdf_available if pdf_available else None,
        )

    @staticmethod
    def _row_portal_id(row: Any) -> str | None:
        links = row.locator("a")
        for index in range(links.count()):
            link = links.nth(index)
            for attribute in ("data-id", "data-chave", "href", "id"):
                value = link.get_attribute(attribute)
                if value:
                    return str(value)
        return None

    @staticmethod
    def _row_has_text(row: Any, text: str) -> bool:
        try:
            return row.get_by_text(text, exact=True).count() > 0
        except Exception:
            return False

    def _next_control(self) -> Any | None:
        candidates = []
        # Bootstrap-style pagers commonly expose the next action through a
        # structural ``next`` class while using only an icon as visible text.
        # Prefer that stable relationship before falling back to accessible
        # names and the final pagination control.
        for selector in (
            ".pagination .next a",
            ".pagination .next button",
            ".pagination li.next a",
            ".pagination li.next button",
            ".pagination [rel=next]",
            ".pagination [aria-label*=próxima i]",
            ".pagination [aria-label*=next i]",
        ):
            try:
                locator = self.page.locator(selector)
                candidates.extend(locator.nth(i) for i in range(locator.count()))
            except Exception:
                continue
        for role in ("link", "button"):
            try:
                locator = self.page.get_by_role(role, name=_NEXT_TEXT_RE)
                candidates.extend(locator.nth(i) for i in range(locator.count()))
            except Exception:
                continue
        try:
            pager = self.page.locator(".pagination, [class*=pagination]").first
            if pager.count():
                links = pager.locator("a,button")
                candidates.extend(links.nth(i) for i in range(links.count()))
        except Exception:
            pass
        for candidate in candidates:
            try:
                text = normalize_text(candidate.inner_text()) or ""
            except Exception:
                text = ""
            if _NEXT_TEXT_RE.search(text) or text in {">", "»", "›"}:
                return candidate
        return None

    @staticmethod
    def _is_disabled(locator: Any) -> bool:
        try:
            if locator.is_disabled():
                return True
        except Exception:
            pass
        for attribute in ("aria-disabled", "disabled", "class"):
            try:
                value = locator.get_attribute(attribute)
            except Exception:
                value = None
            if attribute == "class" and value and "disabled" in value.casefold():
                return True
            if attribute != "class" and str(value).casefold() in {"true", "disabled", ""}:
                return True
        return False

    def _wait_page_change(self, before: tuple[str, ...]) -> None:
        self._check_cancelled()
        try:
            self.page.wait_for_function(
                """(previous) => {
                    const row = document.querySelector('table tbody tr');
                    if (!row) return true;
                    return (row.innerText || '') !== previous;
                }""",
                before[0] if before else "",
                timeout=self.config.page_timeout_seconds * 1000,
            )
        except Exception as exc:
            raise QueryTimeout("A próxima página não terminou de carregar.") from exc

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
        return note.portal_id or f"row:{note.source_page}:{note.row_index}"

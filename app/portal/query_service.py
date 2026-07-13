"""Synchronous notes query executed only by the portal-owned worker thread."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from app.domain.enums import NoteDirection, PortalStatus
from app.domain.note import PortalNote
from app.domain.operation import QueryFilters
from app.portal.models import PortalBrowserConfig
from app.portal.pages.issued_notes_page import IssuedNotesPage
from app.portal.pages.received_notes_page import ReceivedNotesPage
from app.portal.query_errors import (
    QueryCaptchaRequired,
    QueryLayoutChanged,
    QuerySessionExpired,
)
from app.portal.state_detector import PortalStateDetector


@dataclass(frozen=True)
class QueryResult:
    notes: tuple[PortalNote, ...]
    pages: int


class PortalQueryService:
    def __init__(
        self,
        page: Any,
        config: PortalBrowserConfig,
        detector: PortalStateDetector,
        *,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        self.page = page
        self.config = config
        self.detector = detector
        self.cancelled = cancelled or (lambda: False)

    def query(
        self,
        filters: QueryFilters,
        *,
        on_status: Callable[[str], None] | None = None,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> QueryResult:
        filters.validate()
        self._check_session()
        notes_page = self._page_for_direction(filters.direction)
        notes_page.navigate(on_status=on_status)
        self._check_session(allow_notes_page=True)
        initial_state = notes_page.apply_filters(filters, on_status=on_status)
        notes = notes_page.collect_all(
            initial_state=initial_state,
            on_status=on_status,
            on_progress=on_progress,
        )
        if not filters.include_cancelled:
            notes = tuple(note for note in notes if not note.is_cancelled)
        pages = max((note.source_page or 1 for note in notes), default=1)
        return QueryResult(notes=notes, pages=pages)

    def _page_for_direction(self, direction: NoteDirection):
        if direction == NoteDirection.RECEIVED:
            return ReceivedNotesPage(
                self.page,
                self.config,
                cancelled=self.cancelled,
            )
        if direction == NoteDirection.ISSUED:
            return IssuedNotesPage(
                self.page,
                self.config,
                cancelled=self.cancelled,
            )
        raise QueryLayoutChanged("Tipo de nota não reconhecido.")

    def _check_session(self, *, allow_notes_page: bool = False) -> None:
        snapshot = self.detector.inspect(self.page)
        # The operator may already have opened NFS-e Recebidas. During the
        # short server-rendering window the detector intentionally reports a
        # layout change because the table is not attached yet. Wait for the
        # confirmed structural controls before deciding that authentication
        # is invalid; the URL is used only to select this bounded wait.
        if snapshot.status == PortalStatus.LAYOUT_CHANGED and self._is_notes_route():
            self._wait_for_notes_structure()
            snapshot = self.detector.inspect(self.page)
        if snapshot.status == PortalStatus.CAPTCHA_REQUIRED:
            raise QueryCaptchaRequired(
                "Resolva a verificação no navegador e tente novamente."
            )
        if snapshot.status == PortalStatus.SESSION_EXPIRED:
            raise QuerySessionExpired(
                "A sessão do portal expirou. Faça login novamente."
            )
        if snapshot.status == PortalStatus.PORTAL_ERROR:
            raise QueryLayoutChanged("A página atual não pertence ao portal permitido.")
        if snapshot.status == PortalStatus.CLOSED:
            raise QueryLayoutChanged("O navegador foi fechado durante a consulta.")
        if not allow_notes_page and snapshot.status not in {
            PortalStatus.AUTHENTICATED_DASHBOARD,
            PortalStatus.AUTHENTICATION_IN_PROGRESS,
            PortalStatus.RECEIVED_NOTES_PAGE,
            PortalStatus.ISSUED_NOTES_PAGE,
        }:
            raise QueryLayoutChanged("A sessão autenticada não foi confirmada.")

    def _is_notes_route(self) -> bool:
        path = urlsplit(str(self.page.url)).path.rstrip("/").casefold()
        return path in {
            "/emissornacional/notas/recebidas",
            "/emissornacional/notas/emitidas",
        }

    def _wait_for_notes_structure(self) -> None:
        try:
            timeout = self.config.page_timeout_seconds * 1000
            self.page.wait_for_selector("#datainicio", timeout=timeout)
            self.page.wait_for_selector("#datafim", timeout=timeout)
            self.page.wait_for_selector("table", timeout=timeout)
        except Exception as exc:
            raise QueryLayoutChanged(
                "A estrutura da página de notas não foi confirmada."
            ) from exc

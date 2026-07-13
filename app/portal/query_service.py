"""Synchronous notes query executed only by the portal-owned worker thread."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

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
        notes_page.apply_filters(filters, on_status=on_status)
        notes = notes_page.collect_all(
            on_status=on_status,
            on_progress=on_progress,
        )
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

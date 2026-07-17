"""Download one note through normal visible portal actions."""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from app.domain.enums import DownloadFormat, FileStatus, NoteDirection
from app.domain.note import PortalNote
from app.domain.operation import DestinationOptions, DownloadSelection
from app.downloads.storage import (
    StoredFileResult,
    cleanup_operation_temp,
    prepare_operation_temp,
    store_validated_download,
)
from app.portal.models import PortalBrowserConfig
from app.portal.pages.base_notes_page import BaseNotesPage, _MemoryRow
from app.portal.query_errors import (
    QueryCancelled,
    QueryCaptchaRequired,
    QueryLayoutChanged,
    QuerySessionExpired,
    QueryTimeout,
)
from app.portal.state_detector import CAPTCHA_MARKERS, SESSION_EXPIRED_MARKERS


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FormatDownloadResult:
    status: FileStatus
    path: Path | None = None
    sha256: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class NoteDownloadResult:
    note: PortalNote
    xml: FormatDownloadResult | None = None
    pdf: FormatDownloadResult | None = None


@dataclass(frozen=True)
class BatchDownloadResult:
    items: tuple[NoteDownloadResult, ...]

    @property
    def file_results(self) -> tuple[FormatDownloadResult, ...]:
        return tuple(
            result
            for item in self.items
            for result in (item.xml, item.pdf)
            if result is not None
        )

    def count(self, *statuses: FileStatus) -> int:
        accepted = set(statuses)
        return sum(result.status in accepted for result in self.file_results)

    @property
    def saved(self) -> int:
        return self.count(FileStatus.DOWNLOADED)

    @property
    def existing(self) -> int:
        return self.count(FileStatus.ALREADY_EXISTS)

    @property
    def unavailable(self) -> int:
        return self.count(FileStatus.UNAVAILABLE)

    @property
    def failed(self) -> int:
        return self.count(FileStatus.INVALID, FileStatus.FAILED)


class PortalBatchDownloadService:
    """Revisit query pages and download the dashboard selection in page order."""

    def __init__(
        self,
        page: Any,
        config: PortalBrowserConfig,
        *,
        cancelled: Callable[[], bool] | None = None,
        on_user_action: Callable[[str], None] | None = None,
    ) -> None:
        self.page = page
        self.config = config
        self.cancelled = cancelled or (lambda: False)
        self.on_user_action = on_user_action

    def download(
        self,
        selection: DownloadSelection,
        *,
        on_status: Callable[[str], None] | None = None,
        on_progress: Callable[[int, int], None] | None = None,
        on_item: Callable[[NoteDownloadResult], None] | None = None,
    ) -> BatchDownloadResult:
        selection.validate()
        from app.portal.pages.issued_notes_page import IssuedNotesPage
        from app.portal.pages.received_notes_page import ReceivedNotesPage

        page_type = (
            ReceivedNotesPage
            if selection.filters.direction == NoteDirection.RECEIVED
            else IssuedNotesPage
        )
        notes_page = page_type(
            self.page,
            self.config,
            cancelled=self.cancelled,
        )
        if on_status:
            on_status("Preparando as páginas para download...")
        notes_page.navigate(on_status=on_status)
        state = notes_page.apply_filters(selection.filters, on_status=on_status)

        by_page: dict[int, list[PortalNote]] = {}
        for note in selection.notes:
            by_page.setdefault(max(1, note.source_page or 1), []).append(note)
        for notes in by_page.values():
            notes.sort(key=lambda item: item.row_index if item.row_index is not None else 10**9)

        operation_temp = prepare_operation_temp(self.config.download_temp_dir)
        results: list[NoteDownloadResult] = []
        total = len(selection.notes)
        current_page = 1
        final_page = max(by_page)
        try:
            downloader = PortalDownloadService(
                self.page,
                self.config,
                notes_page,
                operation_temp=operation_temp,
                destination=selection.destination,
                direction=selection.filters.direction,
                date_from=selection.filters.date_from,
                date_to=selection.filters.date_to,
                cancelled=self.cancelled,
                on_user_action=self.on_user_action,
            )
            while current_page <= final_page:
                self._check_cancelled()
                for note in by_page.get(current_page, []):
                    self._check_cancelled()
                    if on_status:
                        on_status(f"Baixando nota {len(results) + 1} de {total}...")
                    result = downloader.download_note(note, selection.filters.file_format)
                    results.append(result)
                    if on_item:
                        on_item(result)
                    if on_progress:
                        on_progress(len(results), total)
                if current_page == final_page:
                    break
                next_state = notes_page.advance_to_next_page(state)
                if next_state is None:
                    raise QueryLayoutChanged(
                        "A paginação terminou antes de localizar todas as notas selecionadas."
                    )
                state = next_state
                current_page += 1
        finally:
            cleanup_operation_temp(operation_temp)
        return BatchDownloadResult(tuple(results))

    def _check_cancelled(self) -> None:
        if self.cancelled():
            raise QueryCancelled("Download cancelado pelo operador.")


class PortalDownloadService:
    def __init__(
        self,
        page: Any,
        config: PortalBrowserConfig,
        notes_page: BaseNotesPage,
        *,
        operation_temp: Path,
        destination: DestinationOptions,
        direction: NoteDirection,
        date_from: date,
        date_to: date,
        cancelled: Callable[[], bool] | None = None,
        on_user_action: Callable[[str], None] | None = None,
    ) -> None:
        self.page = page
        self.config = config
        self.notes_page = notes_page
        self.operation_temp = operation_temp
        self.destination = destination
        self.direction = direction
        self.date_from = date_from
        self.date_to = date_to
        self.cancelled = cancelled or (lambda: False)
        self.on_user_action = on_user_action

    def download_note(
        self,
        note: PortalNote,
        file_format: DownloadFormat,
    ) -> NoteDownloadResult:
        xml: FormatDownloadResult | None = None
        pdf: FormatDownloadResult | None = None
        if file_format in {DownloadFormat.XML, DownloadFormat.BOTH}:
            xml = self._attempt_format(note, "xml")
        if file_format in {DownloadFormat.PDF, DownloadFormat.BOTH}:
            pdf = self._attempt_format(note, "pdf")
        return NoteDownloadResult(note=note, xml=xml, pdf=pdf)

    def _attempt_format(self, note: PortalNote, extension: str) -> FormatDownloadResult:
        self._check_cancelled()
        availability = note.xml_available if extension == "xml" else note.pdf_available
        if availability is False:
            return FormatDownloadResult(FileStatus.UNAVAILABLE)
        try:
            stored = self._download_and_store(note, extension)
            return self._stored_result(stored)
        except (QueryCancelled, QueryCaptchaRequired, QuerySessionExpired):
            raise
        except Exception as exc:
            logger.warning(
                "Download %s falhou para a assinatura %s: %s.",
                extension.upper(),
                note.row_signature or "indisponível",
                type(exc).__name__,
            )
            return FormatDownloadResult(
                FileStatus.FAILED,
                error=f"{type(exc).__name__}: não foi possível salvar {extension.upper()}.",
            )

    def _download_and_store(self, note: PortalNote, extension: str) -> StoredFileResult:
        row = self._find_row(note)
        action = self._visible_download_action(row, extension)
        if action is None:
            self._open_action_menu(row)
            try:
                self.page.wait_for_timeout(200)
            except Exception:
                pass
            action = self._visible_download_action(row, extension)
        if action is None:
            from app.downloads.validator import FileValidation

            return StoredFileResult(
                FileStatus.UNAVAILABLE,
                None,
                None,
                FileValidation(False, f"{extension.upper()} indisponível no portal.", 0),
            )
        temporary = self.operation_temp / f"{uuid.uuid4().hex}.{extension}.download"
        temporary.parent.mkdir(parents=True, exist_ok=True)
        try:
            download = self._click_and_wait_download(action)
            self._check_cancelled(download=download)
            failure = download.failure()
            if failure:
                raise QueryTimeout(f"O portal não concluiu o download {extension.upper()}.")
            download.save_as(str(temporary))
            self._check_cancelled()
            return store_validated_download(
                temporary,
                note=note,
                extension=extension,
                options=self.destination,
                direction=self.direction,
                date_from=self.date_from,
                date_to=self.date_to,
            )
        finally:
            temporary.unlink(missing_ok=True)

    def _click_and_wait_download(self, action: Any) -> Any:
        """Click once and distinguish downloads from human-action states."""
        if not hasattr(self.page, "on"):
            # Deterministic compatibility path for unit doubles.
            with self.page.expect_download(
                timeout=self.config.download_timeout_seconds * 1_000
            ) as download_info:
                self._click_action(action)
            return download_info.value

        downloads: list[Any] = []
        popups: list[Any] = []

        def capture_download(download: Any) -> None:
            downloads.append(download)

        def capture_page(new_page: Any) -> None:
            popups.append(new_page)
            try:
                new_page.on("download", capture_download)
            except Exception:
                pass

        context = getattr(self.page, "context", None)
        self.page.on("download", capture_download)
        if context is not None:
            context.on("page", capture_page)
        original_url = str(getattr(self.page, "url", ""))
        captcha_notified = False
        try:
            self._click_action(action)
            deadline = time.monotonic() + self.config.download_timeout_seconds
            while time.monotonic() < deadline:
                self._check_cancelled(download=downloads[0] if downloads else None)
                if downloads:
                    return downloads[0]
                if self._human_verification_visible():
                    message = (
                        "Resolva a verificação no navegador; o download continuará "
                        "automaticamente."
                    )
                    if self.on_user_action is None:
                        raise QueryCaptchaRequired(message)
                    if not captcha_notified:
                        self.on_user_action(message)
                        captcha_notified = True
                    try:
                        self.page.wait_for_timeout(250)
                    except Exception:
                        time.sleep(0.25)
                    continue
                captcha_notified = False
                if self._session_expired_visible():
                    raise QuerySessionExpired(
                        "A sessão expirou durante o download. Faça login novamente."
                    )
                if popups and time.monotonic() + 3 < deadline:
                    # Give a popup a short window to emit its own download. If it
                    # remains a viewer, report the observed branch explicitly.
                    popup = popups[-1]
                    try:
                        popup.wait_for_timeout(250)
                    except Exception:
                        pass
                    if downloads:
                        return downloads[0]
                    if time.monotonic() >= deadline - self.config.download_timeout_seconds + 3:
                        raise QueryLayoutChanged(
                            "O documento abriu em nova aba; o controle de download precisa ser validado."
                        )
                current_url = str(getattr(self.page, "url", ""))
                if current_url != original_url:
                    raise QueryLayoutChanged(
                        "A ação abriu o documento na página atual em vez de baixar."
                    )
                try:
                    self.page.wait_for_timeout(250)
                except Exception:
                    time.sleep(0.25)
            raise QueryTimeout("O portal não iniciou o download dentro do tempo limite.")
        finally:
            try:
                self.page.remove_listener("download", capture_download)
            except Exception:
                pass
            if context is not None:
                try:
                    context.remove_listener("page", capture_page)
                except Exception:
                    pass

    def _human_verification_visible(self) -> bool:
        if self._visible_selector(
            '#modalCaptcha.show, #modalCaptcha[style*="display: block"], '
            'iframe[src*="hcaptcha" i], .h-captcha'
        ):
            return True
        return self._visible_texts(CAPTCHA_MARKERS)

    def _session_expired_visible(self) -> bool:
        return self._visible_texts(SESSION_EXPIRED_MARKERS)

    def _visible_texts(self, texts: tuple[str, ...]) -> bool:
        for text in texts:
            try:
                locator = self.page.get_by_text(text, exact=False)
                if any(locator.nth(index).is_visible() for index in range(locator.count())):
                    return True
            except Exception:
                continue
        return False

    def _visible_selector(self, selector: str) -> bool:
        try:
            locator = self.page.locator(selector)
            return any(locator.nth(index).is_visible() for index in range(locator.count()))
        except Exception:
            return False

    def _find_row(self, note: PortalNote) -> Any:
        table = self.notes_page._table()
        batch = self.notes_page._fast_extract_rows(table)
        if batch is None:
            raise QueryLayoutChanged("A tabela foi redesenhada antes do download.")
        _headers, raw_rows = batch
        real_rows = table.locator("tbody tr")
        for index, raw in enumerate(raw_rows):
            memory_row = _MemoryRow(raw)
            signature = self.notes_page._row_signature(memory_row)
            if note.row_signature and signature == note.row_signature:
                return real_rows.nth(index)
            candidate = self.notes_page._row_to_note(
                memory_row,
                [str(value) for value in raw.get("cells", [])],
                note.source_page or 1,
                index,
                column_map=self.notes_page._column_map_from_headers(_headers),
            )
            if (
                note.portal_id
                and candidate.portal_id == note.portal_id
                or note.portal_key
                and candidate.portal_key == note.portal_key
            ):
                return real_rows.nth(index)
        raise QueryLayoutChanged("A nota não foi reencontrada na página atual.")

    @classmethod
    def _visible_download_action(cls, row: Any, extension: str) -> Any | None:
        labels = (
            ("Download XML",)
            if extension == "xml"
            else ("Download PDF", "Download DANFSe", "DANFSe")
        )
        for label in labels:
            try:
                exact = row.get_by_text(label, exact=True)
                visible = cls._first_visible(exact)
                if visible is not None:
                    return visible
            except Exception:
                pass
        try:
            fallback = row.get_by_text(
                re.compile(
                    r"\bxml\b" if extension == "xml" else r"\b(?:pdf|danfse)\b",
                    re.IGNORECASE,
                )
            )
            return cls._first_visible(fallback)
        except Exception:
            return None

    @classmethod
    def _open_action_menu(cls, row: Any) -> None:
        for selector in (
            '.menu-suspenso-tabela > a.icone-trigger',
            'a.icone-trigger',
            '[data-bs-toggle="dropdown"]',
            '[data-toggle="dropdown"]',
            '.dropdown-toggle',
            '[aria-haspopup="true"]',
        ):
            try:
                trigger = cls._first_visible(row.locator(selector))
            except Exception:
                trigger = None
            if trigger is not None:
                cls._click_action(trigger)
                return
        raise QueryLayoutChanged("O menu de ações da nota não foi encontrado.")

    @staticmethod
    def _first_visible(locator: Any) -> Any | None:
        for index in range(locator.count()):
            candidate = locator.nth(index)
            try:
                if candidate.is_visible():
                    return candidate
            except Exception:
                # Unit doubles without visibility semantics represent a visible item.
                return candidate
        return None

    @staticmethod
    def _click_action(action: Any) -> None:
        try:
            action.click(timeout=5_000)
        except TypeError:
            action.click()

    @staticmethod
    def _stored_result(stored: StoredFileResult) -> FormatDownloadResult:
        if stored.status == FileStatus.UNAVAILABLE:
            return FormatDownloadResult(FileStatus.UNAVAILABLE)
        return FormatDownloadResult(
            status=stored.status,
            path=stored.path,
            sha256=stored.sha256,
            error=None if stored.validation.valid else stored.validation.reason,
        )

    def _check_cancelled(self, *, download: Any | None = None) -> None:
        if not self.cancelled():
            return
        if download is not None:
            try:
                download.cancel()
            except Exception:
                pass
        raise QueryCancelled("Download cancelado pelo operador.")

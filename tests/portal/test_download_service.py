from datetime import date
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfWriter

from app.domain.enums import DownloadFormat, FileStatus, NoteDirection
from app.domain.note import PortalNote
from app.domain.operation import DestinationOptions, DownloadSelection, QueryFilters
from app.portal.download_service import (
    BatchDownloadResult,
    FormatDownloadResult,
    NoteDownloadResult,
    PortalBatchDownloadService,
    PortalDownloadService,
)
from app.portal.models import PortalBrowserConfig, ResultTableState
from app.portal.query_errors import QueryCaptchaRequired


VALID_XML = b"<NFSe><infNFSe><nNFSe>123</nNFSe></infNFSe></NFSe>"


def valid_pdf() -> bytes:
    output = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(output)
    return output.getvalue()


class FakeAction:
    def __init__(self, available=True, *, visible=True, on_click=None):
        self.available = available
        self.visible = visible
        self.on_click = on_click
        self.clicks = 0

    @property
    def first(self):
        return self

    def count(self):
        return int(self.available)

    def nth(self, index):
        if index != 0 or not self.available:
            raise IndexError(index)
        return self

    def is_visible(self):
        return self.available and self.visible

    def click(self, timeout=None):
        del timeout
        self.clicks += 1
        if self.on_click:
            self.on_click()


class FakeRow:
    def __init__(self, available=("xml", "pdf")):
        self.available = set(available)
        self.actions = {}

    def get_by_text(self, label, exact=True):
        del exact
        text = str(getattr(label, "pattern", label)).casefold()
        extension = "xml" if "xml" in text else "pdf" if "pdf" in text else ""
        action = self.actions.setdefault(extension, FakeAction(extension in self.available))
        return action

    def locator(self, _selector):
        return FakeAction(False)


class FakeDownload:
    def __init__(self, payload: bytes | None = None, *, save_error=False):
        self.payload = payload or b""
        self.save_error = save_error
        self.cancelled = False

    def failure(self):
        return None

    def save_as(self, path):
        if self.save_error:
            raise RuntimeError("synthetic download failure")
        Path(path).write_bytes(self.payload)

    def cancel(self):
        self.cancelled = True


class FakeDownloadInfo:
    def __init__(self, download):
        self.value = download

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False


class FakePage:
    def __init__(self, downloads):
        self.downloads = list(downloads)

    def expect_download(self, *, timeout):
        assert timeout > 0
        return FakeDownloadInfo(self.downloads.pop(0))


class TestDownloadService(PortalDownloadService):
    __test__ = False

    def __init__(self, *args, row, **kwargs):
        super().__init__(*args, **kwargs)
        self.row = row

    def _find_row(self, note):
        del note
        return self.row


def config(tmp_path: Path) -> PortalBrowserConfig:
    return PortalBrowserConfig(
        automation_enabled=True,
        base_url="https://www.nfse.gov.br/EmissorNacional/Login",
        allowed_hosts=("www.nfse.gov.br",),
        user_data_dir=tmp_path / "profile",
        download_temp_dir=tmp_path / "downloads",
        diagnostics_dir=tmp_path / "diagnostics",
    )


def note(**changes) -> PortalNote:
    values = {
        "portal_id": "fixture-1",
        "row_signature": "row-1",
        "note_number": "123",
        "issue_date": date(2026, 7, 13),
        "issuer_cnpj": "00902087300013",
        "xml_available": True,
        "pdf_available": True,
    }
    values.update(changes)
    return PortalNote(**values)


def service(tmp_path: Path, downloads, *, row=None, cancelled=None):
    operation_temp = tmp_path / "temp"
    operation_temp.mkdir()
    return TestDownloadService(
        FakePage(downloads),
        config(tmp_path),
        object(),
        row=row or FakeRow(),
        operation_temp=operation_temp,
        destination=DestinationOptions(tmp_path / "destination"),
        direction=NoteDirection.RECEIVED,
        date_from=date(2026, 7, 1),
        date_to=date(2026, 7, 13),
        cancelled=cancelled,
    )


def test_xml_is_captured_validated_and_stored(tmp_path: Path) -> None:
    downloader = service(tmp_path, [FakeDownload(VALID_XML)])

    result = downloader.download_note(note(), DownloadFormat.XML)

    assert result.xml is not None
    assert result.xml.status == FileStatus.DOWNLOADED
    assert result.xml.path is not None and result.xml.path.read_bytes() == VALID_XML
    assert downloader.row.actions["xml"].clicks == 1


def test_unavailable_format_does_not_click_portal(tmp_path: Path) -> None:
    downloader = service(tmp_path, [], row=FakeRow(available=()))

    result = downloader.download_note(
        note(xml_available=False),
        DownloadFormat.XML,
    )

    assert result.xml is not None and result.xml.status == FileStatus.UNAVAILABLE
    assert downloader.row.actions == {}


def test_pdf_failure_does_not_remove_valid_xml(tmp_path: Path) -> None:
    downloader = service(
        tmp_path,
        [FakeDownload(VALID_XML), FakeDownload(save_error=True)],
    )

    result = downloader.download_note(note(), DownloadFormat.BOTH)

    assert result.xml is not None and result.xml.status == FileStatus.DOWNLOADED
    assert result.xml.path is not None and result.xml.path.is_file()
    assert result.pdf is not None and result.pdf.status == FileStatus.FAILED


def test_xml_failure_still_attempts_pdf(tmp_path: Path) -> None:
    downloader = service(
        tmp_path,
        [FakeDownload(save_error=True), FakeDownload(save_error=True)],
    )

    result = downloader.download_note(note(), DownloadFormat.BOTH)

    assert result.xml is not None and result.xml.status == FileStatus.FAILED
    assert result.pdf is not None and result.pdf.status == FileStatus.FAILED
    assert downloader.row.actions["xml"].clicks == 1
    assert downloader.row.actions["pdf"].clicks == 1


def test_captcha_after_click_pauses_immediately_instead_of_timing_out(tmp_path: Path) -> None:
    class EventPage:
        url = "https://www.nfse.gov.br/EmissorNacional/Notas/Recebidas"
        context = None

        def on(self, _event, _callback):
            pass

        def remove_listener(self, _event, _callback):
            pass

        def wait_for_timeout(self, _milliseconds):
            pass

    class CaptchaService(TestDownloadService):
        def _human_verification_visible(self):
            return True

    operation_temp = tmp_path / "temp"
    operation_temp.mkdir()
    row = FakeRow()
    downloader = CaptchaService(
        EventPage(),
        config(tmp_path),
        object(),
        row=row,
        operation_temp=operation_temp,
        destination=DestinationOptions(tmp_path / "destination"),
        direction=NoteDirection.RECEIVED,
        date_from=date(2026, 7, 1),
        date_to=date(2026, 7, 13),
    )

    with pytest.raises(QueryCaptchaRequired, match="verificação"):
        downloader.download_note(note(), DownloadFormat.XML)

    assert row.actions["xml"].clicks == 1


def test_hidden_download_action_is_clicked_only_after_opening_menu(tmp_path: Path) -> None:
    class MenuRow(FakeRow):
        def __init__(self):
            super().__init__()
            self.xml = FakeAction(True, visible=False)
            self.trigger = FakeAction(True, on_click=self.show_xml)

        def show_xml(self):
            self.xml.visible = True

        def get_by_text(self, label, exact=True):
            del exact
            return self.xml if "XML" in str(label).upper() else FakeAction(False)

        def locator(self, selector):
            if "icone-trigger" in selector:
                return self.trigger
            return FakeAction(False)

    row = MenuRow()
    downloader = service(tmp_path, [FakeDownload(VALID_XML)], row=row)

    result = downloader.download_note(note(), DownloadFormat.XML)

    assert result.xml is not None and result.xml.status == FileStatus.DOWNLOADED
    assert row.trigger.clicks == 1
    assert row.xml.clicks == 1


def test_pdf_action_accepts_portal_danfse_label(tmp_path: Path) -> None:
    class DanfseRow(FakeRow):
        def get_by_text(self, label, exact=True):
            del exact
            text = str(getattr(label, "pattern", label)).casefold()
            return FakeAction("danfse" in text)

    downloader = service(
        tmp_path,
        [FakeDownload(valid_pdf())],
        row=DanfseRow(),
    )

    result = downloader.download_note(note(), DownloadFormat.PDF)

    assert result.pdf is not None
    assert result.pdf.status == FileStatus.DOWNLOADED


def test_batch_download_revisits_source_pages_in_order_and_cleans_temp(
    tmp_path: Path, monkeypatch
) -> None:
    current_page = {"value": 1}
    page_visits = []
    stable = ResultTableState(1, False, True, False, False, False, signature=("row",))

    class FakeNotesPage:
        def __init__(self, page, cfg, *, cancelled):
            del page, cfg
            self.cancelled = cancelled

        def navigate(self, on_status=None):
            if on_status:
                on_status("navigate")

        def apply_filters(self, filters, on_status=None):
            del filters
            current_page["value"] = 1
            if on_status:
                on_status("filter")
            return stable

        def advance_to_next_page(self, state):
            assert state is stable
            current_page["value"] += 1
            return stable

    class FakePerNoteDownloader:
        def __init__(self, *args, **kwargs):
            del args, kwargs

        def download_note(self, selected_note, file_format):
            assert file_format == DownloadFormat.XML
            page_visits.append((current_page["value"], selected_note.source_page))
            return NoteDownloadResult(
                selected_note,
                xml=FormatDownloadResult(FileStatus.DOWNLOADED),
            )

    monkeypatch.setattr(
        "app.portal.pages.received_notes_page.ReceivedNotesPage",
        FakeNotesPage,
    )
    monkeypatch.setattr(
        "app.portal.download_service.PortalDownloadService",
        FakePerNoteDownloader,
    )
    cfg = config(tmp_path)
    selection = DownloadSelection(
        filters=QueryFilters(
            direction=NoteDirection.RECEIVED,
            date_from=date(2026, 7, 1),
            date_to=date(2026, 7, 13),
            file_format=DownloadFormat.XML,
        ),
        notes=(note(source_page=3), note(portal_id="fixture-2", source_page=1)),
        destination=DestinationOptions(tmp_path / "destination"),
    )
    progress = []

    result = PortalBatchDownloadService(object(), cfg).download(
        selection,
        on_progress=lambda current, total: progress.append((current, total)),
    )

    assert page_visits == [(1, 1), (3, 3)]
    assert progress == [(1, 2), (2, 2)]
    assert result.saved == 2
    assert list(cfg.download_temp_dir.glob("*")) == []


def test_batch_summary_preserves_partial_xml_pdf_outcome() -> None:
    result = BatchDownloadResult(
        (
            NoteDownloadResult(
                note(),
                xml=FormatDownloadResult(FileStatus.DOWNLOADED),
                pdf=FormatDownloadResult(FileStatus.FAILED, error="synthetic"),
            ),
        )
    )

    assert result.saved == 1
    assert result.failed == 1

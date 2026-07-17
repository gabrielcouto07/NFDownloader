from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt

from app.desktop.main_window import MainWindow
from app.domain.enums import FileStatus
from app.domain.note import PortalNote
from app.portal.download_service import (
    BatchDownloadResult,
    FormatDownloadResult,
    NoteDownloadResult,
)
from app.persistence import LocalDatabase, SettingsRepository


class FakePortalController(QObject):
    status_changed = Signal(str)
    message_changed = Signal(str)
    failed = Signal(str)
    error_occurred = Signal(str, str)
    browser_opened = Signal()
    waiting_for_login = Signal()
    authentication_detected = Signal()
    authentication_failed = Signal(str)
    user_action_required = Signal(str)
    session_expired = Signal(str)
    portal_error = Signal(str)
    operation_finished = Signal(str)
    query_started = Signal()
    query_status_changed = Signal(str)
    query_progress = Signal(int, int)
    query_completed = Signal(object)
    query_empty = Signal()
    query_failed = Signal(str, str)
    query_cancelled = Signal()
    download_started = Signal(int)
    download_status_changed = Signal(str)
    download_progress = Signal(int, int)
    download_item_completed = Signal(object)
    download_completed = Signal(object)
    download_failed = Signal(str, str)
    download_cancelled = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.open_calls = 0
        self.close_calls = 0
        self.shutdown_calls = 0
        self.query_calls = []
        self.download_calls = []
        self.cancel_calls = 0

    def open_portal(self) -> None:
        self.open_calls += 1

    def close_portal(self) -> None:
        self.close_calls += 1

    def check_session(self) -> None:
        pass

    def clear_session(self) -> None:
        pass

    def query_notes(self, filters) -> None:
        self.query_calls.append(filters)

    def cancel_query(self) -> None:
        self.cancel_calls += 1

    def download_notes(self, selection) -> None:
        self.download_calls.append(selection)

    def cancel_operation(self) -> None:
        self.cancel_calls += 1

    def shutdown(self) -> None:
        self.shutdown_calls += 1


def make_window(tmp_path: Path) -> tuple[MainWindow, FakePortalController]:
    database = LocalDatabase(tmp_path / "desktop.db")
    database.initialize()
    controller = FakePortalController()
    return MainWindow(controller, SettingsRepository(database)), controller


def test_window_has_portal_filters_destination_and_no_server_dependency(qapp, tmp_path) -> None:
    window, controller = make_window(tmp_path)

    assert window.windowTitle() == "Fiscal Downloader"
    assert window.connection_panel.status_value.text() == "Fechado"
    assert window.filter_panel.received_radio.isChecked() is True
    assert window.destination_panel.path_field.isReadOnly() is True
    assert window.filter_panel.isEnabled() is False
    assert window.query_button.isEnabled() is False

    QTest.mouseClick(window.connection_panel.open_button, Qt.MouseButton.LeftButton)
    controller.browser_opened.emit()
    qapp.processEvents()
    QTest.mouseClick(window.connection_panel.close_button, Qt.MouseButton.LeftButton)
    assert controller.open_calls == 1
    assert controller.close_calls == 1
    window.close()


def test_dashboard_authentication_signal_enables_filters_and_keeps_window_responsive(
    qapp, tmp_path
) -> None:
    window, controller = make_window(tmp_path)

    window.show()
    controller.browser_opened.emit()
    controller.authentication_detected.emit()
    qapp.processEvents()

    assert window.connection_panel.status_value.text() == "Autenticado"
    assert window.connection_panel.open_button.isEnabled() is False
    assert window.connection_panel.close_button.isEnabled() is True
    assert window.filter_panel.isEnabled() is True
    assert window.filter_panel.date_from.isEnabled() is True
    assert window.filter_panel.received_radio.isEnabled() is True
    assert window.query_button.isEnabled() is True
    assert window.isVisible() is True
    assert "Filtros liberados" in window.statusBar().currentMessage()
    window.close()


def test_session_expiration_disables_filters_again(qapp, tmp_path) -> None:
    window, controller = make_window(tmp_path)
    controller.authentication_detected.emit()
    controller.session_expired.emit("A sessão expirou.")
    qapp.processEvents()

    assert window.filter_panel.isEnabled() is False
    assert window.query_button.isEnabled() is False
    window.close()


def test_worker_finished_signal_does_not_close_main_window(qapp, tmp_path) -> None:
    window, controller = make_window(tmp_path)
    window.show()
    controller.operation_finished.emit("authenticated_dashboard")
    qapp.processEvents()

    assert window.isVisible() is True
    window.close()


def test_browser_closed_status_does_not_close_main_window(qapp, tmp_path) -> None:
    window, controller = make_window(tmp_path)
    window.show()
    controller.status_changed.emit("Fechado")
    qapp.processEvents()

    assert window.isVisible() is True
    window.close()


def test_operator_can_choose_writable_destination(qapp, tmp_path, monkeypatch) -> None:
    window, _ = make_window(tmp_path)
    destination = tmp_path / "selected"
    monkeypatch.setattr(
        "app.desktop.main_window.QFileDialog.getExistingDirectory",
        lambda *args, **kwargs: str(destination),
    )

    QTest.mouseClick(window.destination_panel.choose_button, Qt.MouseButton.LeftButton)

    assert window.destination_panel.path() == str(destination.resolve())
    assert window.settings_repository.get("last_destination") == str(destination.resolve())
    window.close()


def test_query_button_sends_filters_to_worker_and_populates_results(qapp, tmp_path) -> None:
    window, controller = make_window(tmp_path)
    controller.authentication_detected.emit()
    qapp.processEvents()

    QTest.mouseClick(window.query_button, Qt.MouseButton.LeftButton)
    assert len(controller.query_calls) == 1
    assert controller.query_calls[0].direction.value == "recebidas"

    note = PortalNote(
        portal_id="fixture-1",
        note_number="123",
        issuer_name="Empresa Fictícia",
        issuer_cnpj="00746905000610",
        competence="07/2026",
        service_value=__import__("decimal").Decimal("2541.50"),
        situation="Ativa",
        xml_available=True,
        pdf_available=True,
    )
    controller.query_started.emit()
    controller.query_completed.emit([note])
    qapp.processEvents()

    assert window.result_count.text() == "1 notas encontradas"
    assert window.result_table.rowCount() == 1
    assert window.query_button.isEnabled() is True
    window.close()


def test_empty_query_clears_results(qapp, tmp_path) -> None:
    window, controller = make_window(tmp_path)
    controller.authentication_detected.emit()
    controller.query_empty.emit()
    qapp.processEvents()
    assert window.result_table.rowCount() == 0
    assert "Nenhuma nota" in window.statusBar().currentMessage()
    window.close()


def test_query_shows_cancel_control_and_sends_cancellation(qapp, tmp_path) -> None:
    window, controller = make_window(tmp_path)

    controller.query_started.emit()
    qapp.processEvents()
    assert window.progress_panel.cancel_button.isEnabled() is True

    QTest.mouseClick(window.progress_panel.cancel_button, Qt.MouseButton.LeftButton)
    assert controller.cancel_calls == 1

    controller.query_cancelled.emit()
    qapp.processEvents()
    assert window.progress_panel.cancel_button.isEnabled() is False
    window.close()


def test_human_verification_message_is_non_modal(qapp, tmp_path) -> None:
    window, controller = make_window(tmp_path)

    controller.user_action_required.emit("Resolva a verificação no navegador.")
    qapp.processEvents()

    assert "verificação" in window.statusBar().currentMessage()
    assert window._user_action_message.isModal() is False
    window._user_action_message.close()
    window.close()


def test_dashboard_sends_selected_notes_and_shows_saved_xml(qapp, tmp_path) -> None:
    window, controller = make_window(tmp_path)
    destination = tmp_path / "downloads"
    destination.mkdir()
    window.destination_panel.set_path(str(destination))
    controller.authentication_detected.emit()
    QTest.mouseClick(window.query_button, Qt.MouseButton.LeftButton)
    selected = PortalNote(
        portal_id="fixture-download",
        row_signature="row-download",
        note_number="123",
        source_page=1,
        row_index=0,
        xml_available=True,
    )
    controller.query_started.emit()
    controller.query_completed.emit([selected])
    qapp.processEvents()

    assert window.download_button.isEnabled() is False
    assert window.result_table.selected_notes() == []
    window.result_table.selectRow(0)
    assert window.result_table.selected_notes() == [selected]
    assert window.download_button.isEnabled() is True
    QTest.mouseClick(window.download_button, Qt.MouseButton.LeftButton)

    assert len(controller.download_calls) == 1
    assert controller.download_calls[0].notes == (selected,)
    saved_path = destination / "saved.xml"
    saved_path.write_text("fixture", encoding="utf-8")
    item_result = NoteDownloadResult(
        selected,
        xml=FormatDownloadResult(
            FileStatus.DOWNLOADED,
            path=saved_path,
            sha256="fixture-hash",
        ),
    )
    batch = BatchDownloadResult((item_result,))
    controller.download_started.emit(1)
    controller.download_item_completed.emit(item_result)
    controller.download_progress.emit(1, 1)
    controller.download_completed.emit(batch)
    qapp.processEvents()

    assert window.result_table.item(0, 7).text() == "Salvo"
    assert "1 salvos" in window.statusBar().currentMessage()
    assert window.progress_panel.cancel_button.isEnabled() is False
    window.close()


def test_dashboard_keeps_partial_xml_success_when_pdf_fails(qapp, tmp_path) -> None:
    window, controller = make_window(tmp_path)
    selected = PortalNote(portal_id="partial", row_signature="partial-row")
    controller.query_completed.emit([selected])
    item_result = NoteDownloadResult(
        selected,
        xml=FormatDownloadResult(FileStatus.DOWNLOADED),
        pdf=FormatDownloadResult(FileStatus.FAILED, error="synthetic"),
    )

    controller.download_started.emit(1)
    controller.download_item_completed.emit(item_result)
    controller.download_completed.emit(BatchDownloadResult((item_result,)))
    qapp.processEvents()

    assert window.result_table.item(0, 7).text() == "Salvo"
    assert window.result_table.item(0, 8).text() == "Falhou"
    assert "1 salvos" in window.statusBar().currentMessage()
    assert "1 falhas" in window.statusBar().currentMessage()
    window.close()

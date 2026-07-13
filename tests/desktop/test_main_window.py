from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt

from app.desktop.main_window import MainWindow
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

    def __init__(self) -> None:
        super().__init__()
        self.open_calls = 0
        self.close_calls = 0
        self.shutdown_calls = 0

    def open_portal(self) -> None:
        self.open_calls += 1

    def close_portal(self) -> None:
        self.close_calls += 1

    def check_session(self) -> None:
        pass

    def clear_session(self) -> None:
        pass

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

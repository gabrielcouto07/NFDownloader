from __future__ import annotations

import logging
import queue
import threading
import time
from pathlib import Path

from PySide6.QtCore import QThread, QTimer, Signal
from PySide6.QtTest import QTest

from app.desktop.controllers.portal_controller import PortalController, PortalWorker
from app.domain.enums import PortalStatus
from app.portal.models import PortalBrowserConfig, PortalStateSnapshot


def config(tmp_path: Path) -> PortalBrowserConfig:
    return PortalBrowserConfig(
        automation_enabled=True,
        base_url="https://www.nfse.gov.br/EmissorNacional/Login",
        allowed_hosts=("www.nfse.gov.br", "nfse.gov.br"),
        user_data_dir=tmp_path / "profile",
        download_temp_dir=tmp_path / "downloads",
        diagnostics_dir=tmp_path / "diagnostics",
        action_delay_ms=0,
        auth_timeout_seconds=10,
        auth_poll_interval_ms=500,
    )


def authenticated_snapshot() -> PortalStateSnapshot:
    return PortalStateSnapshot(
        PortalStatus.AUTHENTICATED_DASHBOARD,
        "www.nfse.gov.br",
        "authenticated_dashboard_markers",
        "https://www.nfse.gov.br/EmissorNacional/Dashboard",
        ("portal_contribuinte_heading", "my_data_navigation"),
    )


def test_worker_emits_authentication_detected_only_once(tmp_path: Path) -> None:
    worker = PortalWorker(config(tmp_path))
    emissions = []
    worker.authentication_detected.connect(lambda: emissions.append("authenticated"))

    worker._publish_snapshot(authenticated_snapshot())
    worker._publish_snapshot(authenticated_snapshot())

    assert emissions == ["authenticated"]


def test_dashboard_success_does_not_close_browser(tmp_path: Path) -> None:
    worker = PortalWorker(config(tmp_path))

    class BrowserStillOpen:
        is_open = True
        close_calls = 0
        minimize_calls = 0

        def close(self) -> None:
            self.close_calls += 1

        def minimize(self) -> bool:
            self.minimize_calls += 1
            return True

    browser = BrowserStillOpen()
    worker.browser = browser  # type: ignore[assignment]
    worker._publish_snapshot(authenticated_snapshot())

    assert browser.close_calls == 0
    assert browser.is_open is True
    assert browser.minimize_calls == 1


def test_detector_exception_emits_error_without_ending_worker(tmp_path: Path) -> None:
    worker = PortalWorker(config(tmp_path))
    worker._owner_thread_id = __import__("threading").get_ident()
    worker._polling = True

    class BrokenSession:
        def current_state(self):
            raise RuntimeError("synthetic detector failure")

    worker.session = BrokenSession()  # type: ignore[assignment]
    errors = []
    worker.error_occurred.connect(lambda summary, details: errors.append((summary, details)))

    worker._poll_owned()

    assert len(errors) == 1
    assert worker._polling is False


def test_detector_exception_does_not_request_application_quit(qapp, tmp_path: Path) -> None:
    quit_signals = []
    qapp.aboutToQuit.connect(lambda: quit_signals.append(True))
    worker = PortalWorker(config(tmp_path))
    worker._owner_thread_id = threading.get_ident()
    worker._polling = True

    class BrokenSession:
        def current_state(self):
            raise RuntimeError("synthetic detector failure")

    worker.session = BrokenSession()  # type: ignore[assignment]
    worker._poll_owned()

    assert quit_signals == []


def test_worker_logs_only_sanitized_structural_authentication_data(
    tmp_path: Path, caplog
) -> None:
    worker = PortalWorker(config(tmp_path))
    unsafe_evidence = PortalStateSnapshot(
        PortalStatus.AUTHENTICATED_DASHBOARD,
        "www.nfse.gov.br",
        "taxpayer-009020873000130",
        "https://www.nfse.gov.br/EmissorNacional/Dashboard",
        ("portal_contribuinte_heading",),
    )

    with caplog.at_level(
        logging.INFO,
        logger="app.desktop.controllers.portal_controller",
    ):
        worker._publish_snapshot(unsafe_evidence)

    output = caplog.text
    assert "009020873000130" not in output
    assert "portal_contribuinte_heading" in output
    assert "Dashboard confirmado" in output


class SlowWorker(QThread):
    status_changed = Signal(str)
    message_changed = Signal(str)
    failed = Signal(str)
    error_occurred = Signal(str, str)
    finished = Signal()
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

    def __init__(self):
        super().__init__()
        self.commands = queue.Queue()

    def open_portal(self) -> None:
        self.commands.put("open")

    def close_portal(self) -> None:
        self.commands.put("close")

    def check_session(self) -> None:
        self.commands.put("check")

    def cancel_authentication(self) -> None:
        self.commands.put("cancel")

    def clear_session(self) -> None:
        self.commands.put("clear")

    def query_notes(self, filters) -> None:
        self.commands.put("query")

    def cancel_query(self) -> None:
        self.cancel_operation()

    def download_notes(self, selection) -> None:
        self.commands.put("download")

    def cancel_operation(self) -> None:
        self.commands.put("cancel_operation")

    def shutdown_runtime(self) -> None:
        self.commands.put("shutdown")

    def run(self) -> None:
        while True:
            command = self.commands.get()
            if command == "open":
                time.sleep(0.2)
            elif command == "shutdown":
                return


def test_worker_activity_does_not_block_qt_main_thread(qapp, tmp_path: Path) -> None:
    controller = PortalController(config(tmp_path), worker_factory=lambda _: SlowWorker())
    ui_ticks = []
    try:
        controller.open_portal()
        QTimer.singleShot(10, lambda: ui_ticks.append("responsive"))
        QTest.qWait(50)

        assert ui_ticks == ["responsive"]
        assert controller.thread.isRunning() is True
        assert controller.worker is controller.thread
    finally:
        controller.shutdown()


def test_thread_shutdown_does_not_request_application_quit(qapp, tmp_path: Path) -> None:
    quit_signals = []
    qapp.aboutToQuit.connect(lambda: quit_signals.append(True))
    controller = PortalController(config(tmp_path))
    try:
        assert controller.thread.isRunning() is True
        controller.shutdown()
        assert controller.thread.isRunning() is False
        assert quit_signals == []
    finally:
        controller.shutdown()

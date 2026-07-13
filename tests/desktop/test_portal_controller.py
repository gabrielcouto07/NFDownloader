from __future__ import annotations

import logging
import time
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal, Slot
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
    assert "Autenticação confirmada" in output


class SlowWorker(QObject):
    status_changed = Signal(str)
    message_changed = Signal(str)
    failed = Signal(str)
    browser_opened = Signal()
    waiting_for_login = Signal()
    authentication_detected = Signal()
    authentication_failed = Signal(str)
    user_action_required = Signal(str)
    session_expired = Signal(str)
    portal_error = Signal(str)
    operation_finished = Signal(str)

    @Slot()
    def open_portal(self) -> None:
        time.sleep(0.2)

    @Slot()
    def close_portal(self) -> None:
        pass

    @Slot()
    def check_session(self) -> None:
        pass

    @Slot()
    def cancel_authentication(self) -> None:
        pass

    @Slot()
    def clear_session(self) -> None:
        pass


def test_worker_activity_does_not_block_qt_main_thread(qapp, tmp_path: Path) -> None:
    controller = PortalController(config(tmp_path), worker_factory=lambda _: SlowWorker())
    ui_ticks = []
    try:
        controller.open_portal()
        QTimer.singleShot(10, lambda: ui_ticks.append("responsive"))
        QTest.qWait(50)

        assert ui_ticks == ["responsive"]
        assert controller.thread.isRunning() is True
    finally:
        controller.shutdown()

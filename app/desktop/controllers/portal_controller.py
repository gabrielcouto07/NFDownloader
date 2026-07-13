"""Keep every Playwright call on one dedicated Qt thread."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QMetaObject, QObject, QThread, Qt, Signal, Slot

from app.domain.enums import PortalStatus
from app.portal import BrowserManager, PortalBrowserConfig, PortalStateDetector, SessionManager
from app.portal.exceptions import PortalError


class PortalWorker(QObject):
    status_changed = Signal(str)
    message_changed = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        config: PortalBrowserConfig,
        *,
        browser_factory: Callable[[PortalBrowserConfig], BrowserManager] = BrowserManager,
    ):
        super().__init__()
        self.config = config
        self.browser_factory = browser_factory
        self.browser: BrowserManager | None = None
        self.session: SessionManager | None = None

    @Slot()
    def open_portal(self) -> None:
        try:
            if self.browser is None:
                self.browser = self.browser_factory(self.config)
                detector = PortalStateDetector(self.config.allowed_hosts)
                self.session = SessionManager(self.browser, detector)
            snapshot = self.session.open_for_manual_login()
            self.status_changed.emit(snapshot.status.value)
            self.message_changed.emit(
                "Faça login e selecione o certificado no navegador."
            )
        except PortalError as exc:
            self.status_changed.emit(PortalStatus.PORTAL_ERROR.value)
            self.failed.emit(str(exc))

    @Slot()
    def close_portal(self) -> None:
        try:
            if self.browser is not None:
                self.browser.close()
            self.status_changed.emit(PortalStatus.CLOSED.value)
            self.message_changed.emit("Abra o portal para começar.")
        except PortalError as exc:
            self.status_changed.emit(PortalStatus.PORTAL_ERROR.value)
            self.failed.emit(str(exc))

    @Slot()
    def check_session(self) -> None:
        if self.session is None:
            self.status_changed.emit(PortalStatus.CLOSED.value)
            self.message_changed.emit("Abra o portal para começar.")
            return
        snapshot = self.session.current_state()
        self.status_changed.emit(snapshot.status.value)
        if snapshot.status == PortalStatus.WAITING_LOGIN:
            self.message_changed.emit("Resolva a verificação no navegador.")

    @Slot()
    def confirm_login(self) -> None:
        try:
            if self.session is None:
                raise PortalError("Abra o portal para começar.")
            snapshot = self.session.confirm_operator_login()
            self.status_changed.emit(snapshot.status.value)
            if snapshot.status == PortalStatus.AUTHENTICATED:
                self.message_changed.emit("Login identificado com sucesso.")
            else:
                self.message_changed.emit(
                    "Confirmação registrada; aguardando evidência validada do portal."
                )
        except PortalError as exc:
            self.status_changed.emit(PortalStatus.PORTAL_ERROR.value)
            self.failed.emit(str(exc))

    @Slot()
    def clear_session(self) -> None:
        try:
            if self.browser is None:
                self.browser = self.browser_factory(self.config)
            self.browser.clear_session()
            self.status_changed.emit(PortalStatus.CLOSED.value)
            self.message_changed.emit("Sessão local removida.")
        except PortalError as exc:
            self.failed.emit(str(exc))


class PortalController(QObject):
    status_changed = Signal(str)
    message_changed = Signal(str)
    failed = Signal(str)
    _open_requested = Signal()
    _close_requested = Signal()
    _check_requested = Signal()
    _confirm_requested = Signal()
    _clear_requested = Signal()

    def __init__(self, config: PortalBrowserConfig):
        super().__init__()
        self.thread = QThread(self)
        self.worker = PortalWorker(config)
        self.worker.moveToThread(self.thread)
        self._open_requested.connect(self.worker.open_portal)
        self._close_requested.connect(self.worker.close_portal)
        self._check_requested.connect(self.worker.check_session)
        self._confirm_requested.connect(self.worker.confirm_login)
        self._clear_requested.connect(self.worker.clear_session)
        self.worker.status_changed.connect(self.status_changed)
        self.worker.message_changed.connect(self.message_changed)
        self.worker.failed.connect(self.failed)
        self.thread.start()

    def open_portal(self) -> None:
        self._open_requested.emit()

    def close_portal(self) -> None:
        self._close_requested.emit()

    def check_session(self) -> None:
        self._check_requested.emit()

    def confirm_login(self) -> None:
        self._confirm_requested.emit()

    def clear_session(self) -> None:
        self._clear_requested.emit()

    def shutdown(self) -> None:
        if not self.thread.isRunning():
            return
        QMetaObject.invokeMethod(
            self.worker,
            "close_portal",
            Qt.ConnectionType.BlockingQueuedConnection,
        )
        self.thread.quit()
        self.thread.wait(5_000)

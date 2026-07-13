"""Keep Playwright calls and authentication polling on one dedicated Qt thread."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from PySide6.QtCore import QMetaObject, QObject, QThread, QTimer, Qt, Signal, Slot

from app.domain.enums import PortalStatus
from app.portal import BrowserManager, PortalBrowserConfig, PortalStateDetector, SessionManager
from app.portal.exceptions import PortalError
from app.portal.models import PortalStateSnapshot


logger = logging.getLogger(__name__)


class PortalWorker(QObject):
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
        self._poll_timer: QTimer | None = None
        self._poll_deadline = 0.0
        self._last_snapshot: PortalStateSnapshot | None = None
        self._authentication_emitted = False

    @Slot()
    def open_portal(self) -> None:
        try:
            if self.browser is None:
                self.browser = self.browser_factory(self.config)
                detector = PortalStateDetector(self.config.allowed_hosts)
                self.session = SessionManager(self.browser, detector)
            self._reset_polling_state()
            snapshot = self.session.open_for_manual_login()
            self.browser_opened.emit()
            self._publish_snapshot(snapshot)
            if snapshot.status != PortalStatus.AUTHENTICATED_DASHBOARD:
                self._start_polling()
        except PortalError as exc:
            self._report_portal_error(str(exc))

    @Slot()
    def close_portal(self) -> None:
        self._stop_polling()
        try:
            if self.browser is not None:
                self.browser.close()
            self._last_snapshot = None
            self.status_changed.emit(PortalStatus.CLOSED.value)
            self.message_changed.emit("Abra o portal para começar.")
            self.operation_finished.emit("browser_closed")
        except PortalError as exc:
            self._report_portal_error(str(exc))

    @Slot()
    def check_session(self) -> None:
        if self.session is None:
            self.status_changed.emit(PortalStatus.CLOSED.value)
            self.message_changed.emit("Abra o portal para começar.")
            return
        try:
            snapshot = self.session.current_state()
            self._publish_snapshot(snapshot)
            if snapshot.status not in {
                PortalStatus.AUTHENTICATED_DASHBOARD,
                PortalStatus.SESSION_EXPIRED,
                PortalStatus.CLOSED,
            }:
                self._start_polling(reset_deadline=False)
        except PortalError as exc:
            self._report_portal_error(str(exc))

    @Slot()
    def cancel_authentication(self) -> None:
        if self._poll_timer is not None and self._poll_timer.isActive():
            self._stop_polling()
            message = "A espera pela autenticação foi cancelada."
            self.authentication_failed.emit(message)
            self.message_changed.emit(message)
            self.operation_finished.emit("cancelled")

    @Slot()
    def clear_session(self) -> None:
        try:
            self._stop_polling()
            if self.browser is None:
                self.browser = self.browser_factory(self.config)
            self.browser.clear_session()
            self.status_changed.emit(PortalStatus.CLOSED.value)
            self.message_changed.emit("Sessão local removida.")
        except PortalError as exc:
            self._report_portal_error(str(exc))

    @Slot()
    def _poll_authentication(self) -> None:
        if self.session is None:
            self._stop_polling()
            return
        try:
            snapshot = self.session.current_state()
            self._publish_snapshot(snapshot)
            if snapshot.status in {
                PortalStatus.AUTHENTICATED_DASHBOARD,
                PortalStatus.SESSION_EXPIRED,
                PortalStatus.CLOSED,
            }:
                self._stop_polling()
                return
            if time.monotonic() >= self._poll_deadline:
                self._stop_polling()
                message = "Tempo limite atingido enquanto aguardava o login manual."
                self.authentication_failed.emit(message)
                self.message_changed.emit(message)
                self.operation_finished.emit("authentication_timeout")
        except PortalError as exc:
            self._stop_polling()
            self._report_portal_error(str(exc))

    def _ensure_timer(self) -> QTimer:
        if self._poll_timer is None:
            self._poll_timer = QTimer(self)
            self._poll_timer.setInterval(self.config.auth_poll_interval_ms)
            self._poll_timer.timeout.connect(self._poll_authentication)
        return self._poll_timer

    def _start_polling(self, *, reset_deadline: bool = True) -> None:
        timer = self._ensure_timer()
        if reset_deadline or self._poll_deadline <= time.monotonic():
            self._poll_deadline = time.monotonic() + self.config.auth_timeout_seconds
        if not timer.isActive():
            timer.start()

    def _stop_polling(self) -> None:
        if self._poll_timer is not None:
            self._poll_timer.stop()

    def _reset_polling_state(self) -> None:
        self._stop_polling()
        self._last_snapshot = None
        self._authentication_emitted = False
        self._poll_deadline = 0.0

    def _publish_snapshot(self, snapshot: PortalStateSnapshot) -> None:
        changed = snapshot != self._last_snapshot
        self._last_snapshot = snapshot
        if changed:
            logger.info("Estado do portal: %s", snapshot.status.name.lower())
            logger.info("URL atual: %s", snapshot.safe_path or "indisponível")
            if snapshot.markers:
                logger.info(
                    "Marcadores estruturais encontrados: %s",
                    ", ".join(snapshot.markers),
                )
            self.status_changed.emit(snapshot.status.value)

        status = snapshot.status
        if status == PortalStatus.WAITING_LOGIN:
            if changed:
                self.waiting_for_login.emit()
            self.message_changed.emit(
                "Aguardando login manual e seleção do certificado no navegador."
            )
        elif status == PortalStatus.AUTHENTICATION_IN_PROGRESS:
            self.message_changed.emit("Autenticação manual em andamento no navegador.")
        elif status == PortalStatus.AUTHENTICATED_DASHBOARD:
            self.message_changed.emit("Login identificado com sucesso.")
            if not self._authentication_emitted:
                self._authentication_emitted = True
                logger.info("Autenticação confirmada.")
                self.authentication_detected.emit()
                self.operation_finished.emit("authenticated_dashboard")
        elif status == PortalStatus.CAPTCHA_REQUIRED:
            if changed:
                message = "Resolva a verificação no navegador; a sessão será reavaliada."
                self.user_action_required.emit(message)
                self.message_changed.emit(message)
        elif status == PortalStatus.SESSION_EXPIRED:
            if changed:
                message = "A sessão expirou. Faça o login manual novamente."
                self.session_expired.emit(message)
                self.message_changed.emit(message)
                self.operation_finished.emit("session_expired")
        elif status == PortalStatus.LAYOUT_CHANGED:
            self.message_changed.emit(
                "Dashboard aberto, mas nenhum marcador autenticado validado foi encontrado."
            )
        elif status == PortalStatus.PORTAL_ERROR and changed:
            message = "Navegação pausada em página ou domínio não reconhecido."
            self.portal_error.emit(message)
            self.message_changed.emit(message)

    def _report_portal_error(self, message: str) -> None:
        self.status_changed.emit(PortalStatus.PORTAL_ERROR.value)
        self.portal_error.emit(message)
        self.failed.emit(message)
        self.operation_finished.emit("portal_error")


class PortalController(QObject):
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
    _open_requested = Signal()
    _close_requested = Signal()
    _check_requested = Signal()
    _cancel_requested = Signal()
    _clear_requested = Signal()

    def __init__(
        self,
        config: PortalBrowserConfig,
        *,
        worker_factory: Callable[[PortalBrowserConfig], PortalWorker] = PortalWorker,
    ):
        super().__init__()
        self.thread = QThread(self)
        self.worker = worker_factory(config)
        self.worker.moveToThread(self.thread)
        self._open_requested.connect(self.worker.open_portal)
        self._close_requested.connect(self.worker.close_portal)
        self._check_requested.connect(self.worker.check_session)
        self._cancel_requested.connect(self.worker.cancel_authentication)
        self._clear_requested.connect(self.worker.clear_session)
        self.worker.status_changed.connect(self.status_changed)
        self.worker.message_changed.connect(self.message_changed)
        self.worker.failed.connect(self.failed)
        self.worker.browser_opened.connect(self.browser_opened)
        self.worker.waiting_for_login.connect(self.waiting_for_login)
        self.worker.authentication_detected.connect(self.authentication_detected)
        self.worker.authentication_failed.connect(self.authentication_failed)
        self.worker.user_action_required.connect(self.user_action_required)
        self.worker.session_expired.connect(self.session_expired)
        self.worker.portal_error.connect(self.portal_error)
        self.worker.operation_finished.connect(self.operation_finished)
        self.thread.start()

    def open_portal(self) -> None:
        self._open_requested.emit()

    def close_portal(self) -> None:
        self._close_requested.emit()

    def check_session(self) -> None:
        self._check_requested.emit()

    def cancel_authentication(self) -> None:
        self._cancel_requested.emit()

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

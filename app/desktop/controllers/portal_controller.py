"""Own the complete synchronous Playwright lifecycle in one Python QThread run."""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, QThread, Signal

from app.desktop.crash_reporting import log_worker_exception
from app.domain.enums import PortalStatus
from app.portal import BrowserManager, PortalBrowserConfig, PortalStateDetector, SessionManager
from app.portal.exceptions import PortalError
from app.portal.models import PortalStateSnapshot


logger = logging.getLogger(__name__)


class PortalWorker(QThread):
    """Run commands and polling in one long-lived Python call stack.

    The synchronous Playwright runtime is created, queried and closed only from
    ``run``. Public methods merely enqueue commands and never touch Playwright.
    """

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

    def __init__(
        self,
        config: PortalBrowserConfig,
        *,
        browser_factory: Callable[[PortalBrowserConfig], BrowserManager] = BrowserManager,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self.config = config
        self.browser_factory = browser_factory
        self.browser: BrowserManager | None = None
        self.session: SessionManager | None = None
        self._commands: queue.Queue[str] = queue.Queue()
        self._polling = False
        self._poll_deadline = 0.0
        self._next_poll_at = 0.0
        self._last_snapshot: PortalStateSnapshot | None = None
        self._authentication_emitted = False
        self._owner_thread_id: int | None = None
        logger.info("Worker do portal criado.")

    def open_portal(self) -> None:
        self._commands.put("open")

    def close_portal(self) -> None:
        self._commands.put("close")

    def check_session(self) -> None:
        self._commands.put("check")

    def cancel_authentication(self) -> None:
        self._commands.put("cancel")

    def clear_session(self) -> None:
        self._commands.put("clear")

    def shutdown_runtime(self) -> None:
        self._commands.put("shutdown")

    def run(self) -> None:
        self._owner_thread_id = threading.get_ident()
        logger.info("Thread dedicada do portal iniciada.")
        should_run = True
        try:
            while should_run:
                try:
                    command = self._commands.get(timeout=self._command_timeout())
                except queue.Empty:
                    self._poll_owned()
                    continue
                should_run = self._execute_command(command)
        except BaseException as exc:
            self._report_runtime_exception("portal_thread.run", exc)
        finally:
            self._stop_polling("thread_shutdown")
            self._close_browser_owned(emit_state=False)
            logger.info("Thread dedicada do portal finalizada.")

    def _command_timeout(self) -> float | None:
        if not self._polling:
            return None
        return max(0.0, self._next_poll_at - time.monotonic())

    def _execute_command(self, command: str) -> bool:
        try:
            if command == "open":
                self._open_owned()
            elif command == "close":
                self._close_browser_owned(emit_state=True)
            elif command == "check":
                self._check_owned()
            elif command == "cancel":
                self._cancel_owned()
            elif command == "clear":
                self._clear_owned()
            elif command == "shutdown":
                return False
            else:
                raise RuntimeError("Comando interno do portal não reconhecido.")
        except BaseException as exc:
            self._report_runtime_exception(f"portal_command:{command}", exc)
        return True

    def _assert_owner_thread(self) -> None:
        current = threading.get_ident()
        if self._owner_thread_id is None or current != self._owner_thread_id:
            raise RuntimeError("Acesso ao Playwright fora da thread proprietária.")

    def _open_owned(self) -> None:
        self._assert_owner_thread()
        if self.browser is None:
            self.browser = self.browser_factory(self.config)
            detector = PortalStateDetector(self.config.allowed_hosts)
            self.session = SessionManager(self.browser, detector)
            logger.info("BrowserManager e sessão criados na thread dedicada.")
        self._reset_authentication_state()
        assert self.session is not None
        snapshot = self.session.open_for_manual_login()
        self.browser_opened.emit()
        self._publish_snapshot(snapshot)
        if snapshot.status == PortalStatus.AUTHENTICATED_DASHBOARD:
            self._stop_polling("authenticated_dashboard")
        else:
            self._start_polling(reset_deadline=True)

    def _close_browser_owned(self, *, emit_state: bool) -> None:
        self._assert_owner_thread()
        self._stop_polling("browser_close")
        if self.browser is not None:
            try:
                self.browser.close()
            except BaseException as exc:
                self._report_runtime_exception("browser.close", exc)
        self._last_snapshot = None
        if emit_state:
            self.status_changed.emit(PortalStatus.CLOSED.value)
            self.message_changed.emit("Abra o portal para começar.")
            self.operation_finished.emit("browser_closed")
            logger.info("Navegador fechado sem encerrar a aplicação.")

    def _check_owned(self) -> None:
        self._assert_owner_thread()
        if self.session is None:
            self.status_changed.emit(PortalStatus.CLOSED.value)
            self.message_changed.emit("Abra o portal para começar.")
            return
        snapshot = self.session.current_state()
        self._publish_snapshot(snapshot)
        if snapshot.status not in {
            PortalStatus.AUTHENTICATED_DASHBOARD,
            PortalStatus.SESSION_EXPIRED,
            PortalStatus.CLOSED,
        }:
            self._start_polling(reset_deadline=False)

    def _clear_owned(self) -> None:
        self._assert_owner_thread()
        self._stop_polling("session_clear")
        if self.browser is None:
            self.browser = self.browser_factory(self.config)
        self.browser.clear_session()
        self.status_changed.emit(PortalStatus.CLOSED.value)
        self.message_changed.emit("Sessão local removida.")

    def _cancel_owned(self) -> None:
        self._assert_owner_thread()
        if self._polling:
            self._stop_polling("cancelled")
            message = "A espera pela autenticação foi cancelada."
            self.authentication_failed.emit(message)
            self.message_changed.emit(message)
            self.operation_finished.emit("cancelled")

    def _poll_owned(self) -> None:
        self._assert_owner_thread()
        if not self._polling or self.session is None:
            return
        try:
            snapshot = self.session.current_state()
            self._publish_snapshot(snapshot)
            if snapshot.status == PortalStatus.AUTHENTICATED_DASHBOARD:
                self._stop_polling("authenticated_dashboard")
                return
            if snapshot.status == PortalStatus.SESSION_EXPIRED:
                self._stop_polling("session_expired")
                return
            if snapshot.status == PortalStatus.CLOSED:
                self._stop_polling("browser_closed")
                logger.info("Navegador fechado manualmente; aplicação permanece ativa.")
                return
            if time.monotonic() >= self._poll_deadline:
                self._stop_polling("authentication_timeout")
                message = "Tempo limite atingido enquanto aguardava o login manual."
                self.authentication_failed.emit(message)
                self.message_changed.emit(message)
                self.operation_finished.emit("authentication_timeout")
                return
            self._next_poll_at = (
                time.monotonic() + self.config.auth_poll_interval_ms / 1_000
            )
        except BaseException as exc:
            self._stop_polling("detector_error")
            self._report_runtime_exception("authentication_detector", exc)

    def _start_polling(self, *, reset_deadline: bool) -> None:
        now = time.monotonic()
        if reset_deadline or self._poll_deadline <= now:
            self._poll_deadline = now + self.config.auth_timeout_seconds
        self._next_poll_at = now + self.config.auth_poll_interval_ms / 1_000
        self._polling = True
        logger.info("Polling de autenticação iniciado.")

    def _stop_polling(self, reason: str) -> None:
        if self._polling:
            logger.info("Polling de autenticação finalizado: %s.", reason)
        self._polling = False

    def _reset_authentication_state(self) -> None:
        self._stop_polling("restart")
        self._last_snapshot = None
        self._authentication_emitted = False
        self._poll_deadline = 0.0
        self._next_poll_at = 0.0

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
                logger.info("Página de Login detectada.")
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
                logger.info("Dashboard confirmado.")
                self.authentication_detected.emit()
                logger.info("Signal authentication_detected emitido.")
                self.operation_finished.emit("authenticated_dashboard")
                if self.browser is not None:
                    logger.info(
                        "Navegador permanece aberto após autenticação: %s.",
                        self.browser.is_open,
                    )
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

    def _report_runtime_exception(self, origin: str, exception: BaseException) -> None:
        details = log_worker_exception(origin, exception)
        summary = "Falha interna na automação do portal. A aplicação permanecerá aberta."
        self._stop_polling("runtime_error")
        self.status_changed.emit(PortalStatus.PORTAL_ERROR.value)
        self.portal_error.emit(summary)
        self.error_occurred.emit(summary, details)
        self.operation_finished.emit("portal_error")


class PortalController(QObject):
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

    def __init__(
        self,
        config: PortalBrowserConfig,
        *,
        worker_factory: Callable[[PortalBrowserConfig], PortalWorker] = PortalWorker,
    ):
        super().__init__()
        self._portal_thread = worker_factory(config)
        self.thread = self._portal_thread
        self.worker = self._portal_thread
        self.worker.status_changed.connect(self.status_changed)
        self.worker.message_changed.connect(self.message_changed)
        self.worker.failed.connect(self.failed)
        self.worker.error_occurred.connect(self.error_occurred)
        self.worker.browser_opened.connect(self.browser_opened)
        self.worker.waiting_for_login.connect(self.waiting_for_login)
        self.worker.authentication_detected.connect(self.authentication_detected)
        self.worker.authentication_failed.connect(self.authentication_failed)
        self.worker.user_action_required.connect(self.user_action_required)
        self.worker.session_expired.connect(self.session_expired)
        self.worker.portal_error.connect(self.portal_error)
        self.worker.operation_finished.connect(self.operation_finished)
        self.worker.finished.connect(self._on_thread_finished)
        self.worker.start()
        logger.info("Referência persistente da thread armazenada; thread iniciada.")

    def open_portal(self) -> None:
        self.worker.open_portal()

    def close_portal(self) -> None:
        self.worker.close_portal()

    def check_session(self) -> None:
        self.worker.check_session()

    def cancel_authentication(self) -> None:
        self.worker.cancel_authentication()

    def clear_session(self) -> None:
        self.worker.clear_session()

    def shutdown(self) -> bool:
        if not self.worker.isRunning():
            return True
        logger.info("Encerramento explícito da thread do portal solicitado.")
        self.worker.shutdown_runtime()
        stopped = self.worker.wait(30_000)
        if not stopped:
            logger.error("A thread do portal não encerrou dentro do timeout seguro.")
        return stopped

    def _on_thread_finished(self) -> None:
        logger.info("Signal thread.finished recebido sem fechar a aplicação.")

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
from app.domain.operation import DownloadSelection, QueryFilters
from app.portal import BrowserManager, PortalBrowserConfig, PortalStateDetector, SessionManager
from app.portal.exceptions import PortalError
from app.portal.models import PortalStateSnapshot
from app.portal.query_errors import (
    QueryCancelled,
    QueryCaptchaRequired,
    QueryError,
    QuerySessionExpired,
)
from app.portal.query_service import PortalQueryService
from app.portal.download_service import PortalBatchDownloadService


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
        self._commands: queue.Queue[tuple[str, object | None]] = queue.Queue()
        self._polling = False
        self._poll_deadline = 0.0
        self._next_poll_at = 0.0
        self._last_snapshot: PortalStateSnapshot | None = None
        self._authentication_emitted = False
        self._query_cancel_event = threading.Event()
        self._query_running = False
        self._worker_state = "idle"
        self._owner_thread_id: int | None = None
        logger.info("Worker do portal criado.")

    def open_portal(self) -> None:
        self._commands.put(("open", None))

    def close_portal(self) -> None:
        self._query_cancel_event.set()
        self._commands.put(("close", None))

    def check_session(self) -> None:
        self._commands.put(("check", None))

    def cancel_authentication(self) -> None:
        self._commands.put(("cancel", None))

    def query_notes(self, filters: QueryFilters) -> None:
        self._query_cancel_event.clear()
        self._commands.put(("query", filters))

    def cancel_query(self) -> None:
        self.cancel_operation()

    def download_notes(self, selection: DownloadSelection) -> None:
        self._query_cancel_event.clear()
        self._commands.put(("download", selection))

    def cancel_operation(self) -> None:
        self._query_cancel_event.set()
        self._commands.put(("cancel_operation", None))

    def clear_session(self) -> None:
        self._query_cancel_event.set()
        self._commands.put(("clear", None))

    def shutdown_runtime(self) -> None:
        self._query_cancel_event.set()
        self._commands.put(("shutdown", None))

    def run(self) -> None:
        self._owner_thread_id = threading.get_ident()
        logger.info("Thread dedicada do portal iniciada.")
        should_run = True
        try:
            while should_run:
                try:
                    command, payload = self._commands.get(timeout=self._command_timeout())
                except queue.Empty:
                    self._poll_owned()
                    continue
                should_run = self._execute_command(command, payload)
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

    def _execute_command(self, command: str, payload: object | None) -> bool:
        try:
            if command == "open":
                self._open_owned()
            elif command == "close":
                self._close_browser_owned(emit_state=True)
            elif command == "check":
                self._check_owned()
            elif command == "cancel":
                self._cancel_owned()
            elif command == "query":
                if not isinstance(payload, QueryFilters):
                    raise TypeError("Filtros de consulta inválidos.")
                self._query_owned(payload)
            elif command == "download":
                if not isinstance(payload, DownloadSelection):
                    raise TypeError("Seleção de download inválida.")
                self._download_owned(payload)
            elif command == "cancel_operation":
                self._query_cancel_event.set()
            elif command == "clear":
                self._clear_owned()
            elif command == "shutdown":
                return False
            else:
                raise RuntimeError("Comando interno do portal não reconhecido.")
        except BaseException as exc:
            self._report_runtime_exception(f"portal_command:{command}", exc)
        return True

    def _query_owned(self, filters: QueryFilters) -> None:
        self._assert_owner_thread()
        if self.browser is None or self.session is None:
            raise QueryError("Abra o portal e conclua o login antes da consulta.")
        self._query_running = True
        self._worker_state = "querying"
        self._query_cancel_event.clear()
        self.query_started.emit()
        self.query_status_changed.emit("Consultando notas...")
        logger.info(
            "Consulta solicitada: tipo=%s período=%s..%s.",
            filters.direction.value,
            filters.date_from.isoformat(),
            filters.date_to.isoformat(),
        )
        try:
            service = PortalQueryService(
                self.browser.page,
                self.config,
                self.session.detector,
                cancelled=self._query_cancel_event.is_set,
            )
            result = service.query(
                filters,
                on_status=self.query_status_changed.emit,
                on_progress=self.query_progress.emit,
            )
            logger.info(
                "Consulta concluída: páginas=%s total=%s.",
                result.pages,
                len(result.notes),
            )
            self._worker_state = "results_ready"
            self.status_changed.emit(
                (
                    PortalStatus.RECEIVED_NOTES_PAGE.value
                    if filters.direction.value == "recebidas"
                    else PortalStatus.ISSUED_NOTES_PAGE.value
                )
            )
            if result.notes:
                self.query_completed.emit(list(result.notes))
            else:
                self.query_empty.emit()
            self.operation_finished.emit("query_completed")
        except QueryCancelled:
            logger.info("Consulta cancelada pelo operador.")
            self.query_cancelled.emit()
            self.operation_finished.emit("query_cancelled")
        except QueryError as exc:
            logger.warning(
                "Consulta falhou em etapa esperada: %s - %s",
                type(exc).__name__,
                str(exc),
            )
            self._worker_state = "error"
            if isinstance(exc, QuerySessionExpired):
                self._restore_browser_owned()
                self.session_expired.emit(str(exc))
            elif isinstance(exc, QueryCaptchaRequired):
                self._request_user_action_owned(str(exc))
            self.query_failed.emit(type(exc).__name__, str(exc))
            self.operation_finished.emit("query_failed")
        except BaseException as exc:
            details = log_worker_exception("query_notes", exc)
            summary = "Falha interna durante a consulta. A aplicação permanecerá aberta."
            self.error_occurred.emit(summary, details)
            self._worker_state = "error"
            self.query_failed.emit("RuntimeError", summary)
            self.operation_finished.emit("query_failed")
        finally:
            self._query_running = False
            self._query_cancel_event.clear()
            if self._worker_state not in {"results_ready", "error"}:
                self._worker_state = "idle"

    def _download_owned(self, selection: DownloadSelection) -> None:
        self._assert_owner_thread()
        if self.browser is None or self.session is None or self.browser.page is None:
            raise QueryError("Abra o portal e conclua o login antes do download.")
        selection.validate()
        self._query_running = True
        self._worker_state = "downloading"
        self._query_cancel_event.clear()
        self.download_started.emit(len(selection.notes))
        self.download_status_changed.emit("Preparando downloads...")
        logger.info(
            "Download solicitado: tipo=%s período=%s..%s notas=%s formato=%s.",
            selection.filters.direction.value,
            selection.filters.date_from.isoformat(),
            selection.filters.date_to.isoformat(),
            len(selection.notes),
            selection.filters.file_format.value,
        )
        try:
            service = PortalBatchDownloadService(
                self.browser.page,
                self.config,
                cancelled=self._query_cancel_event.is_set,
                on_user_action=self._request_user_action_owned,
            )
            result = service.download(
                selection,
                on_status=self.download_status_changed.emit,
                on_progress=self.download_progress.emit,
                on_item=self.download_item_completed.emit,
            )
            logger.info(
                "Download concluído: arquivos=%s novos=%s existentes=%s "
                "indisponíveis=%s falhas=%s.",
                len(result.file_results),
                result.saved,
                result.existing,
                result.unavailable,
                result.failed,
            )
            self._worker_state = "results_ready"
            self.download_completed.emit(result)
            self.operation_finished.emit("download_completed")
        except QueryCancelled:
            logger.info("Download cancelado pelo operador.")
            self._worker_state = "results_ready"
            self.download_cancelled.emit()
            self.operation_finished.emit("download_cancelled")
        except QueryError as exc:
            logger.warning(
                "Download falhou em etapa esperada: %s - %s",
                type(exc).__name__,
                str(exc),
            )
            self._worker_state = "error"
            if isinstance(exc, QuerySessionExpired):
                self._restore_browser_owned()
                self.session_expired.emit(str(exc))
            elif isinstance(exc, QueryCaptchaRequired):
                self._request_user_action_owned(str(exc))
            self.download_failed.emit(type(exc).__name__, str(exc))
            self.operation_finished.emit("download_failed")
        except BaseException as exc:
            details = log_worker_exception("download_notes", exc)
            summary = "Falha interna durante o download. A aplicação permanecerá aberta."
            self.error_occurred.emit(summary, details)
            self._worker_state = "error"
            self.download_failed.emit("RuntimeError", summary)
            self.operation_finished.emit("download_failed")
        finally:
            self._query_running = False
            self._query_cancel_event.clear()
            if self._worker_state == "results_ready":
                self._minimize_browser_owned()

    def _request_user_action_owned(self, message: str) -> None:
        self._restore_browser_owned()
        self.user_action_required.emit(message)
        self.message_changed.emit(message)

    def _minimize_browser_owned(self) -> None:
        if self.browser is None:
            return
        minimize = getattr(self.browser, "minimize", None)
        if callable(minimize):
            minimize()

    def _restore_browser_owned(self) -> None:
        if self.browser is None:
            return
        restore = getattr(self.browser, "restore", None)
        if callable(restore):
            restore()

    def _assert_owner_thread(self) -> None:
        current = threading.get_ident()
        if self._owner_thread_id is None or current != self._owner_thread_id:
            raise RuntimeError("Acesso ao Playwright fora da thread proprietária.")

    def _open_owned(self) -> None:
        self._assert_owner_thread()
        self._worker_state = "opening_browser"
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
            self._worker_state = "authenticated"
            self._stop_polling("authenticated_dashboard")
        else:
            self._worker_state = "waiting_for_login"
            self._start_polling(reset_deadline=True)

    def _close_browser_owned(self, *, emit_state: bool) -> None:
        self._assert_owner_thread()
        self._worker_state = "closing"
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
        self._worker_state = "idle"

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
            self._worker_state = "authenticated"
            self.message_changed.emit("Login identificado com sucesso.")
            if not self._authentication_emitted:
                self._authentication_emitted = True
                logger.info("Dashboard confirmado.")
                self._minimize_browser_owned()
                self.authentication_detected.emit()
                logger.info("Signal authentication_detected emitido.")
                self.operation_finished.emit("authenticated_dashboard")
                if self.browser is not None:
                    logger.info(
                        "Navegador permanece aberto após autenticação: %s.",
                        self.browser.is_open,
                    )
        elif status == PortalStatus.CAPTCHA_REQUIRED:
            self._worker_state = "captcha_required"
            if changed:
                self._restore_browser_owned()
                message = "Resolva a verificação no navegador; a sessão será reavaliada."
                self.user_action_required.emit(message)
                self.message_changed.emit(message)
        elif status == PortalStatus.SESSION_EXPIRED:
            self._worker_state = "error"
            if changed:
                self._restore_browser_owned()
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
        self.worker.query_started.connect(self.query_started)
        self.worker.query_status_changed.connect(self.query_status_changed)
        self.worker.query_progress.connect(self.query_progress)
        self.worker.query_completed.connect(self.query_completed)
        self.worker.query_empty.connect(self.query_empty)
        self.worker.query_failed.connect(self.query_failed)
        self.worker.query_cancelled.connect(self.query_cancelled)
        self.worker.download_started.connect(self.download_started)
        self.worker.download_status_changed.connect(self.download_status_changed)
        self.worker.download_progress.connect(self.download_progress)
        self.worker.download_item_completed.connect(self.download_item_completed)
        self.worker.download_completed.connect(self.download_completed)
        self.worker.download_failed.connect(self.download_failed)
        self.worker.download_cancelled.connect(self.download_cancelled)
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

    def query_notes(self, filters: QueryFilters) -> None:
        self.worker.query_notes(filters)

    def cancel_query(self) -> None:
        self.worker.cancel_query()

    def download_notes(self, selection: DownloadSelection) -> None:
        self.worker.download_notes(selection)

    def cancel_operation(self) -> None:
        self.worker.cancel_operation()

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

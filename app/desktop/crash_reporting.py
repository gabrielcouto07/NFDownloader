"""Sanitized persistent diagnostics for uncaught desktop exceptions."""

from __future__ import annotations

import asyncio
import faulthandler
import logging
import re
import sys
import threading
import traceback
from pathlib import Path
from types import TracebackType
from typing import Any

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtWidgets import QApplication, QMessageBox


logger = logging.getLogger(__name__)

_URL_QUERY = re.compile(r"(https?://[^\s?#]+)(?:\?[^\s#]*)?(?:#[^\s]*)?", re.IGNORECASE)
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(authorization|cookie|token|access_token|refresh_token|code|password|senha)"
    r"\s*[:=]\s*([^\s,;]+)"
)
_FISCAL_IDENTIFIER = re.compile(r"(?<!\d)(?:\d[.\-/ ]*){11,18}(?!\d)")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")

_fault_file: Any | None = None
_exception_bridge: "ExceptionBridge | None" = None


def sanitize_diagnostic_text(value: str) -> str:
    """Keep stack structure while removing URL parameters and sensitive values."""
    text = _URL_QUERY.sub(r"\1", str(value))
    text = _SECRET_ASSIGNMENT.sub(lambda match: f"{match.group(1)}=[redacted]", text)
    text = _FISCAL_IDENTIFIER.sub("[fiscal-id-redacted]", text)
    text = _EMAIL.sub("[email-redacted]", text)
    return text


def configure_desktop_logging(log_path: Path, level: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    if not any(getattr(handler, "_fiscal_console", False) for handler in root.handlers):
        # Keep normal lifecycle logs on stdout so PowerShell's ``2>&1 | Tee``
        # does not render every INFO line as a NativeCommandError. Unhandled
        # tracebacks still use stderr through sys.excepthook/faulthandler.
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(formatter)
        console._fiscal_console = True  # type: ignore[attr-defined]
        root.addHandler(console)

    resolved = log_path.resolve()
    if not any(
        isinstance(handler, logging.FileHandler)
        and Path(handler.baseFilename).resolve() == resolved
        for handler in root.handlers
    ):
        file_handler = logging.FileHandler(resolved, encoding="utf-8")
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)


class ExceptionBridge(QObject):
    error_ready = Signal(str, str)

    def __init__(self, application: QApplication):
        super().__init__(application)
        self.error_ready.connect(self._show_error)

    @Slot(str, str)
    def _show_error(self, title: str, message: str) -> None:
        QMessageBox.critical(None, title, message)


def _record_exception(
    origin: str,
    exc_type: type[BaseException],
    exc_value: BaseException,
    exc_traceback: TracebackType | None,
) -> None:
    formatted = "".join(
        traceback.format_exception(exc_type, exc_value, exc_traceback)
    )
    sanitized = sanitize_diagnostic_text(formatted)
    logger.critical("Exceção não tratada em %s:\n%s", origin, sanitized)
    if _exception_bridge is not None:
        _exception_bridge.error_ready.emit(
            "Erro inesperado",
            "A aplicação encontrou um erro e registrou o diagnóstico sanitizado em "
            "logs/desktop_crash.log. A janela permanecerá aberta quando possível.",
        )


def install_asyncio_exception_handler(loop: asyncio.AbstractEventLoop) -> None:
    def handle_asyncio_exception(
        active_loop: asyncio.AbstractEventLoop,
        context: dict[str, Any],
    ) -> None:
        exception = context.get("exception")
        if isinstance(exception, BaseException):
            _record_exception(
                "asyncio",
                type(exception),
                exception,
                exception.__traceback__,
            )
            return
        message = sanitize_diagnostic_text(str(context.get("message", "erro assíncrono")))
        logger.error("Exceção de loop asyncio sem traceback: %s", message)

    loop.set_exception_handler(handle_asyncio_exception)


def install_global_exception_handlers(
    application: QApplication,
    log_path: Path,
) -> ExceptionBridge:
    global _exception_bridge, _fault_file

    log_path.parent.mkdir(parents=True, exist_ok=True)
    _exception_bridge = ExceptionBridge(application)
    application._desktop_exception_bridge = _exception_bridge  # type: ignore[attr-defined]

    if _fault_file is None or _fault_file.closed:
        _fault_file = log_path.open("a", encoding="utf-8")
    faulthandler.enable(file=_fault_file, all_threads=True)

    def system_hook(
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_traceback: TracebackType | None,
    ) -> None:
        _record_exception("main", exc_type, exc_value, exc_traceback)

    def thread_hook(args: threading.ExceptHookArgs) -> None:
        thread_name = args.thread.name if args.thread is not None else "unknown"
        _record_exception(
            f"thread:{thread_name}",
            args.exc_type,
            args.exc_value,
            args.exc_traceback,
        )

    sys.excepthook = system_hook
    threading.excepthook = thread_hook

    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        running_loop = None
    if running_loop is not None:
        install_asyncio_exception_handler(running_loop)

    logger.info("Handlers globais de exceção instalados.")
    return _exception_bridge


def log_worker_exception(origin: str, exception: BaseException) -> str:
    """Log a caught worker exception with a complete but sanitized stack."""
    formatted = "".join(
        traceback.format_exception(type(exception), exception, exception.__traceback__)
    )
    sanitized = sanitize_diagnostic_text(formatted)
    logger.error("Exceção capturada em %s:\n%s", origin, sanitized)
    return sanitized

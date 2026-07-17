"""Desktop bootstrap and single-instance protection."""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QLockFile
from PySide6.QtWidgets import QApplication, QMessageBox

from app.config import PROJECT_ROOT, Settings
from app.certificate import CertificateStoreService, WindowsCertificateProvider
from app.desktop.catalog_controller import CatalogController
from app.desktop.catalog_window import CatalogMainWindow
from app.desktop.crash_reporting import (
    configure_desktop_logging,
    install_global_exception_handlers,
)
from app.desktop.workflow import DesktopWorkflowService
from app.persistence import LocalDatabase, SettingsRepository


class ApplicationLock:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = QLockFile(str(path))
        self._lock.setStaleLockTime(30_000)

    def acquire(self) -> bool:
        return self._lock.tryLock(0)

    def release(self) -> None:
        self._lock.unlock()


def build_main_window(settings: Settings) -> CatalogMainWindow:
    settings.prepare_local_directories()
    database = LocalDatabase(settings.get_desktop_database_path())
    database.initialize()
    repository = SettingsRepository(database)
    certificate_service = CertificateStoreService(WindowsCertificateProvider())
    workflow = DesktopWorkflowService(settings, certificate_service, database)
    controller = CatalogController(workflow)
    return CatalogMainWindow(
        controller,
        repository,
        environment=settings.adn_environment,
    )


def run_application(argv: list[str] | None = None, *, settings: Settings | None = None) -> int:
    active_settings = settings or Settings()
    application = QApplication.instance() or QApplication(argv or [])
    application.setApplicationName(active_settings.app_name)
    crash_log = active_settings.get_desktop_database_path().parent / "logs" / "desktop_crash.log"
    configure_desktop_logging(crash_log, active_settings.log_level)
    install_global_exception_handlers(application, crash_log)
    logger = logging.getLogger(__name__)
    logger.info("QApplication criada.")
    application.aboutToQuit.connect(
        lambda: logger.info(
            "QApplication.aboutToQuit emitido; janela principal ainda visível: %s.",
            bool(getattr(application, "_main_window", None))
            and application._main_window.isVisible(),
        )
    )
    lock = ApplicationLock(active_settings.get_application_lock_path())
    if not lock.acquire():
        QMessageBox.warning(None, active_settings.app_name, "Fiscal Downloader já está em execução.")
        return 2
    try:
        window = build_main_window(active_settings)
        application._main_window = window  # type: ignore[attr-defined]
        logger.info("MainWindow criada.")
        window.show()
        logger.info("MainWindow exibida; event loop será iniciado.")
        return application.exec()
    finally:
        window = locals().get("window")
        if window is not None:
            logger.info("Encerramento do desktop solicitado pelo event loop.")
            window.controller.shutdown()
        lock.release()

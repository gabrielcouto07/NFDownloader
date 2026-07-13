"""Desktop bootstrap and single-instance protection."""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QLockFile
from PySide6.QtWidgets import QApplication, QMessageBox

from app.config import Settings
from app.desktop.controllers.portal_controller import PortalController
from app.desktop.main_window import MainWindow
from app.persistence import LocalDatabase, SettingsRepository
from app.portal import PortalBrowserConfig


class ApplicationLock:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = QLockFile(str(path))
        self._lock.setStaleLockTime(30_000)

    def acquire(self) -> bool:
        return self._lock.tryLock(0)

    def release(self) -> None:
        self._lock.unlock()


def build_main_window(settings: Settings) -> MainWindow:
    settings.prepare_local_directories()
    database = LocalDatabase(settings.get_desktop_database_path())
    database.initialize()
    repository = SettingsRepository(database)
    portal_config = PortalBrowserConfig.from_app_settings(settings)
    controller = PortalController(portal_config)
    return MainWindow(controller, repository)


def run_application(argv: list[str] | None = None, *, settings: Settings | None = None) -> int:
    active_settings = settings or Settings()
    logging.basicConfig(
        level=getattr(logging, active_settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    application = QApplication.instance() or QApplication(argv or [])
    application.setApplicationName(active_settings.app_name)
    lock = ApplicationLock(active_settings.get_application_lock_path())
    if not lock.acquire():
        QMessageBox.warning(None, active_settings.app_name, "Fiscal Downloader já está em execução.")
        return 2
    try:
        window = build_main_window(active_settings)
        window.show()
        return application.exec()
    finally:
        lock.release()

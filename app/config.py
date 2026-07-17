"""Configuration for the local desktop application."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parent.parent
OFFICIAL_PORTAL_LOGIN_URL = "https://www.nfse.gov.br/EmissorNacional/Login"


def _application_data_root() -> Path:
    base = os.getenv("LOCALAPPDATA") or os.getenv("APPDATA")
    if base:
        return Path(base) / "FiscalDownloader"
    return PROJECT_ROOT / "data"


class Settings(BaseSettings):
    """Non-sensitive desktop and browser settings."""

    app_name: str = "Fiscal Downloader"
    timezone: str = "America/Sao_Paulo"
    log_level: str = "INFO"

    adn_environment: str = "homologacao"
    adn_timeout_seconds: int = 30
    adn_rate_limit_default_seconds: int = 900
    adn_max_batches_per_update: int = 1000
    catalog_root: str = str(_application_data_root() / "catalog")
    desktop_update_on_open: bool = False

    portal_automation_enabled: bool = True
    portal_base_url: str = OFFICIAL_PORTAL_LOGIN_URL
    portal_allowed_hosts: str = "www.nfse.gov.br,nfse.gov.br"
    portal_browser: str = "chromium"
    portal_headless: bool = False
    portal_user_data_dir: str = "./data/browser_profile"
    portal_download_temp_dir: str = "./data/downloads_temp"
    portal_diagnostics_dir: str = "./data/portal_diagnostics"
    portal_action_delay_ms: int = 300
    portal_page_timeout_seconds: int = 60
    portal_auth_timeout_seconds: int = 300
    portal_auth_poll_interval_ms: int = 750
    portal_results_stable_reads: int = 3
    portal_results_poll_interval_ms: int = 250
    portal_max_pages: int = 100
    portal_max_notes: int = 10_000
    portal_download_timeout_seconds: int = 120
    portal_max_download_retries: int = 2
    portal_max_period_days: int = 30
    portal_require_manual_login: bool = True
    portal_keep_browser_open: bool = True

    desktop_database_path: str = str(_application_data_root() / "fiscal_downloader.db")
    desktop_remember_last_destination: bool = True

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    def resolve_path(self, value: str) -> Path:
        path = Path(value).expanduser()
        if path.is_absolute():
            return path.resolve()
        return (PROJECT_ROOT / path).resolve()

    def get_portal_user_data_dir(self) -> Path:
        return self.resolve_path(self.portal_user_data_dir)

    def get_portal_download_temp_dir(self) -> Path:
        return self.resolve_path(self.portal_download_temp_dir)

    def get_portal_diagnostics_dir(self) -> Path:
        return self.resolve_path(self.portal_diagnostics_dir)

    def get_desktop_database_path(self) -> Path:
        return self.resolve_path(self.desktop_database_path)

    def get_catalog_root(self) -> Path:
        return self.resolve_path(self.catalog_root)

    def get_application_lock_path(self) -> Path:
        return (self.get_desktop_database_path().parent / "fiscal_downloader.lock").resolve()

    def prepare_local_directories(self) -> None:
        """Create only local technical directories, never a destination folder."""
        self.get_portal_user_data_dir().parent.mkdir(parents=True, exist_ok=True)
        self.get_portal_download_temp_dir().mkdir(parents=True, exist_ok=True)
        self.get_portal_diagnostics_dir().mkdir(parents=True, exist_ok=True)
        self.get_desktop_database_path().parent.mkdir(parents=True, exist_ok=True)
        self.get_catalog_root().mkdir(parents=True, exist_ok=True)


settings = Settings()

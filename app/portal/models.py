"""Selector-free portal browser models."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.domain.enums import PortalStatus
from app.portal.exceptions import PortalConfigurationError


@dataclass(frozen=True)
class PortalStateSnapshot:
    status: PortalStatus
    host: str | None
    evidence: str
    safe_path: str | None = None
    markers: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResultTableState:
    """Sanitized structural state observed while a result table settles."""

    result_count: int
    no_results: bool
    loading_finished: bool
    layout_changed: bool
    session_expired: bool
    captcha_required: bool
    table_count: int = 0
    tbody_count: int = 0
    visible_count: int = 0
    hidden_count: int = 0
    visual_count: int | None = None
    signature: tuple[str, ...] = ()


@dataclass(frozen=True)
class PortalBrowserConfig:
    automation_enabled: bool
    base_url: str
    allowed_hosts: tuple[str, ...]
    user_data_dir: Path
    download_temp_dir: Path
    diagnostics_dir: Path
    browser: str = "chromium"
    headless: bool = False
    action_delay_ms: int = 300
    page_timeout_seconds: int = 60
    auth_timeout_seconds: int = 300
    auth_poll_interval_ms: int = 750
    results_stable_reads: int = 3
    results_poll_interval_ms: int = 250
    max_pages: int = 100
    max_notes: int = 10_000
    download_timeout_seconds: int = 120
    max_download_retries: int = 2
    max_period_days: int = 30
    require_manual_login: bool = True
    keep_browser_open: bool = True

    @classmethod
    def from_app_settings(cls, source: Any) -> "PortalBrowserConfig":
        config = cls(
            automation_enabled=bool(source.portal_automation_enabled),
            base_url=str(source.portal_base_url).strip(),
            allowed_hosts=tuple(
                item.strip().lower().rstrip(".")
                for item in str(source.portal_allowed_hosts).split(",")
                if item.strip()
            ),
            user_data_dir=source.get_portal_user_data_dir(),
            download_temp_dir=source.get_portal_download_temp_dir(),
            diagnostics_dir=source.get_portal_diagnostics_dir(),
            browser=str(source.portal_browser).strip().lower(),
            headless=bool(source.portal_headless),
            action_delay_ms=int(source.portal_action_delay_ms),
            page_timeout_seconds=int(source.portal_page_timeout_seconds),
            auth_timeout_seconds=int(source.portal_auth_timeout_seconds),
            auth_poll_interval_ms=int(source.portal_auth_poll_interval_ms),
            results_stable_reads=int(source.portal_results_stable_reads),
            results_poll_interval_ms=int(source.portal_results_poll_interval_ms),
            max_pages=int(source.portal_max_pages),
            max_notes=int(source.portal_max_notes),
            download_timeout_seconds=int(source.portal_download_timeout_seconds),
            max_download_retries=int(source.portal_max_download_retries),
            max_period_days=int(source.portal_max_period_days),
            require_manual_login=bool(source.portal_require_manual_login),
            keep_browser_open=bool(source.portal_keep_browser_open),
        )
        return config

    def validate(self) -> None:
        if not self.automation_enabled:
            raise PortalConfigurationError("A automação do portal está desativada.")
        parsed = urlsplit(self.base_url)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme.lower() != "https" or not host:
            raise PortalConfigurationError(
                "Configure uma URL HTTPS do portal confirmada pelo time fiscal."
            )
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise PortalConfigurationError(
                "A URL do portal não pode conter credenciais, parâmetros ou fragmentos."
            )
        if not self.allowed_hosts or not self.is_host_allowed(host):
            raise PortalConfigurationError("A URL configurada está fora dos domínios permitidos.")
        if self.browser not in {"chromium", "chrome", "msedge"}:
            raise PortalConfigurationError("Use Chromium, Chrome ou Edge.")
        if self.headless:
            raise PortalConfigurationError("O navegador deve permanecer visível.")
        if not self.require_manual_login:
            raise PortalConfigurationError("O login deve permanecer manual.")
        if (
            self.action_delay_ms < 0
            or self.page_timeout_seconds <= 0
            or self.auth_timeout_seconds <= 0
            or not 500 <= self.auth_poll_interval_ms <= 1_000
            or not 2 <= self.results_stable_reads <= 10
            or not 50 <= self.results_poll_interval_ms <= 2_000
            or self.max_pages <= 0
            or self.max_notes <= 0
            or self.download_timeout_seconds <= 0
            or self.max_download_retries < 0
            or self.max_period_days <= 0
        ):
            raise PortalConfigurationError("Os tempos configurados são inválidos.")
        if self.user_data_dir.resolve() == self.download_temp_dir.resolve():
            raise PortalConfigurationError("Perfil e temporários devem usar pastas diferentes.")

    def is_host_allowed(self, host: str) -> bool:
        normalized = host.lower().rstrip(".")
        return normalized in self.allowed_hosts

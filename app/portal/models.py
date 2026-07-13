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


@dataclass(frozen=True)
class PortalBrowserConfig:
    base_url: str
    allowed_hosts: tuple[str, ...]
    user_data_dir: Path
    download_temp_dir: Path
    browser: str = "chromium"
    headless: bool = False
    action_delay_ms: int = 300
    page_timeout_seconds: int = 60
    require_manual_login: bool = True
    keep_browser_open: bool = True

    @classmethod
    def from_app_settings(cls, source: Any) -> "PortalBrowserConfig":
        config = cls(
            base_url=str(source.portal_base_url).strip(),
            allowed_hosts=tuple(
                item.strip().lower().rstrip(".")
                for item in str(source.portal_allowed_hosts).split(",")
                if item.strip()
            ),
            user_data_dir=source.get_portal_user_data_dir(),
            download_temp_dir=source.get_portal_download_temp_dir(),
            browser=str(source.portal_browser).strip().lower(),
            headless=bool(source.portal_headless),
            action_delay_ms=int(source.portal_action_delay_ms),
            page_timeout_seconds=int(source.portal_page_timeout_seconds),
            require_manual_login=bool(source.portal_require_manual_login),
            keep_browser_open=bool(source.portal_keep_browser_open),
        )
        return config

    def validate(self) -> None:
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
        if not self.allowed_hosts or not any(
            host == allowed or host.endswith(f".{allowed}") for allowed in self.allowed_hosts
        ):
            raise PortalConfigurationError("A URL configurada está fora dos domínios permitidos.")
        if self.browser not in {"chromium", "chrome", "msedge"}:
            raise PortalConfigurationError("Use Chromium, Chrome ou Edge.")
        if self.headless:
            raise PortalConfigurationError("O navegador deve permanecer visível.")
        if not self.require_manual_login:
            raise PortalConfigurationError("O login deve permanecer manual.")
        if self.action_delay_ms < 0 or self.page_timeout_seconds <= 0:
            raise PortalConfigurationError("Os tempos configurados são inválidos.")
        if self.user_data_dir.resolve() == self.download_temp_dir.resolve():
            raise PortalConfigurationError("Perfil e temporários devem usar pastas diferentes.")

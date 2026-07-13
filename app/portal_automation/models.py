"""Small, selector-free models used by the browser/login POC."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.portal_automation.exceptions import PortalConfigurationError


class PortalSessionState(str, Enum):
    """States that can be established without inspecting portal internals."""

    BROWSER_CLOSED = "browser_closed"
    WAITING_FOR_LOGIN = "waiting_for_login"
    AUTHENTICATED = "authenticated"
    OUTSIDE_ALLOWED_DOMAIN = "outside_allowed_domain"


@dataclass(frozen=True)
class PortalStateSnapshot:
    """Non-sensitive view of the current POC session state."""

    state: PortalSessionState
    host: str | None
    evidence: str


@dataclass(frozen=True)
class PortalBrowserConfig:
    """Validated runtime settings for one persistent browser instance."""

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
    def from_app_settings(cls, settings: Any) -> "PortalBrowserConfig":
        """Build a POC config without coupling this package to global settings."""
        allowed_hosts = tuple(
            host.strip().lower().rstrip(".")
            for host in str(settings.portal_allowed_hosts).split(",")
            if host.strip()
        )
        config = cls(
            base_url=str(settings.portal_base_url).strip(),
            allowed_hosts=allowed_hosts,
            user_data_dir=settings.get_portal_user_data_dir(),
            download_temp_dir=settings.get_portal_download_temp_dir(),
            browser=str(settings.portal_browser).strip().lower(),
            headless=bool(settings.portal_headless),
            action_delay_ms=int(settings.portal_action_delay_ms),
            page_timeout_seconds=int(settings.portal_page_timeout_seconds),
            require_manual_login=bool(settings.portal_require_manual_login),
            keep_browser_open=bool(settings.portal_keep_browser_open),
        )
        config.validate()
        return config

    def validate(self) -> None:
        """Reject unsafe settings before creating or opening a profile."""
        parsed = urlsplit(self.base_url)
        host = (parsed.hostname or "").lower().rstrip(".")

        if parsed.scheme.lower() != "https" or not host:
            raise PortalConfigurationError(
                "PORTAL_BASE_URL deve ser uma URL HTTPS completa e confirmada pelo operador."
            )
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise PortalConfigurationError(
                "PORTAL_BASE_URL nao pode conter credenciais, query string ou fragmento."
            )
        if not self.allowed_hosts:
            raise PortalConfigurationError("PORTAL_ALLOWED_HOSTS deve conter ao menos um dominio.")
        if not any(host == allowed or host.endswith(f".{allowed}") for allowed in self.allowed_hosts):
            raise PortalConfigurationError(
                "PORTAL_BASE_URL esta fora dos dominios explicitamente permitidos."
            )
        if self.browser not in {"chromium", "chrome"}:
            raise PortalConfigurationError("PORTAL_BROWSER deve ser 'chromium' ou 'chrome'.")
        if self.headless:
            raise PortalConfigurationError("A POC exige PORTAL_HEADLESS=false.")
        if not self.require_manual_login:
            raise PortalConfigurationError("A POC exige PORTAL_REQUIRE_MANUAL_LOGIN=true.")
        if self.action_delay_ms < 0:
            raise PortalConfigurationError("PORTAL_ACTION_DELAY_MS nao pode ser negativo.")
        if self.page_timeout_seconds <= 0:
            raise PortalConfigurationError("PORTAL_PAGE_TIMEOUT_SECONDS deve ser maior que zero.")
        if self.user_data_dir.resolve() == self.download_temp_dir.resolve():
            raise PortalConfigurationError(
                "O perfil persistente e a pasta temporaria de downloads devem ser separados."
            )

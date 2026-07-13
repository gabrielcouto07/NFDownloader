"""Lifecycle management for one visible persistent Playwright browser."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from app.portal_automation.exceptions import (
    PortalBrowserLaunchError,
    PortalNavigationError,
)
from app.portal_automation.models import PortalBrowserConfig
from app.portal_automation.profile_guard import DedicatedProfileGuard


logger = logging.getLogger(__name__)


class BrowserManager:
    """Own exactly one persistent context and its dedicated profile lock."""

    def __init__(
        self,
        config: PortalBrowserConfig,
        *,
        playwright_factory: Callable[[], Any] | None = None,
    ):
        self.config = config
        self._playwright_factory = playwright_factory
        self._playwright_controller: Any | None = None
        self._playwright: Any | None = None
        self._context: Any | None = None
        self._page: Any | None = None
        self._profile_guard = DedicatedProfileGuard(config.user_data_dir)
        self._browser_was_closed = False

    @property
    def page(self) -> Any | None:
        """Return the active page, if the operator has not closed it."""
        if self._page is None or self._page.is_closed():
            return None
        return self._page

    @property
    def is_open(self) -> bool:
        """Return whether the managed browser page is still available."""
        return self.page is not None and not self._browser_was_closed

    def open(self) -> Any:
        """Start Chromium/Chrome visibly with persistent local state."""
        if self.is_open:
            return self._page

        self.config.validate()
        if self._context is not None or self._playwright is not None:
            self._cleanup_runtime()
        self._profile_guard.acquire()

        try:
            self.config.download_temp_dir.mkdir(parents=True, exist_ok=True)
            if self._playwright_factory is None:
                from playwright.sync_api import sync_playwright

                self._playwright_factory = sync_playwright

            self._playwright_controller = self._playwright_factory()
            self._playwright = self._playwright_controller.start()
            launch_options: dict[str, Any] = {
                "headless": False,
                "slow_mo": self.config.action_delay_ms,
                "accept_downloads": True,
                "downloads_path": str(self.config.download_temp_dir),
                "timeout": self.config.page_timeout_seconds * 1000,
            }
            if self.config.browser == "chrome":
                launch_options["channel"] = "chrome"

            self._context = self._playwright.chromium.launch_persistent_context(
                str(self.config.user_data_dir),
                **launch_options,
            )
            timeout_ms = self.config.page_timeout_seconds * 1000
            self._context.set_default_timeout(timeout_ms)
            self._context.set_default_navigation_timeout(timeout_ms)
            self._context.on("close", self._on_context_closed)
            self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
            self._browser_was_closed = False
            logger.info("Navegador persistente visivel iniciado com perfil dedicado local.")
            return self._page
        except Exception as exc:
            self._cleanup_runtime()
            raise PortalBrowserLaunchError(
                "Nao foi possivel iniciar o navegador da POC. "
                "Confirme a instalacao com 'python -m playwright install chromium'."
            ) from exc

    def navigate_to_portal(self) -> Any:
        """Open only the configured entry URL; perform no portal interaction."""
        page = self.open()
        try:
            page.goto(
                self.config.base_url,
                wait_until="domcontentloaded",
                timeout=self.config.page_timeout_seconds * 1000,
            )
        except Exception as exc:
            raise PortalNavigationError(
                "Nao foi possivel abrir a URL configurada do portal. "
                "Nenhuma credencial ou dado de sessao foi registrado."
            ) from exc
        logger.info("Pagina inicial do dominio permitido aberta para autenticacao manual.")
        return page

    def close(self, *, force: bool = False) -> bool:
        """Close the context, unless the operator requested it to remain open."""
        if self.config.keep_browser_open and not force:
            return False
        self._cleanup_runtime()
        return True

    def _on_context_closed(self, *args: Any) -> None:
        self._browser_was_closed = True
        logger.info("Navegador da POC foi fechado.")

    def _cleanup_runtime(self) -> None:
        context = self._context
        playwright = self._playwright
        self._context = None
        self._page = None
        self._playwright = None
        self._playwright_controller = None
        try:
            if context is not None:
                context.close()
        except Exception:
            logger.warning("O contexto do navegador ja estava indisponivel durante o encerramento.")
        finally:
            try:
                if playwright is not None:
                    playwright.stop()
            finally:
                self._profile_guard.release()
                self._browser_was_closed = True

    def __enter__(self) -> "BrowserManager":
        self.open()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close(force=True)

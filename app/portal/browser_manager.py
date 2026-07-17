"""Visible browser lifecycle for assisted portal use."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from app.portal.exceptions import PortalBrowserError, PortalNavigationError
from app.portal.models import PortalBrowserConfig
from app.portal.profile_guard import DedicatedProfileGuard


logger = logging.getLogger(__name__)


class BrowserManager:
    """Own one persistent browser context and never access credentials."""

    def __init__(
        self,
        config: PortalBrowserConfig,
        *,
        playwright_factory: Callable[[], Any] | None = None,
    ):
        self.config = config
        self._factory = playwright_factory
        self._runtime: Any | None = None
        self._context: Any | None = None
        self._page: Any | None = None
        self._guard = DedicatedProfileGuard(config.user_data_dir)
        self._closed = True
        self._window_minimized = False
        self._observed_hosts: set[str] = set()
        self._owner_thread_id = threading.get_ident()

    @property
    def page(self) -> Any | None:
        self._assert_owner_thread()
        if self._page is None or self._page.is_closed():
            return None
        return self._page

    @property
    def is_open(self) -> bool:
        return self.page is not None and not self._closed

    @property
    def observed_hosts(self) -> tuple[str, ...]:
        """Return hostnames only; paths, queries and fragments are never retained."""
        return tuple(sorted(self._observed_hosts))

    def open(self) -> Any:
        self._assert_owner_thread()
        if self.is_open:
            return self._page
        self.config.validate()
        if self._context is not None or self._runtime is not None:
            self.close()
        self._guard.acquire()
        try:
            self.config.download_temp_dir.mkdir(parents=True, exist_ok=True)
            if self._factory is None:
                from playwright.sync_api import sync_playwright

                self._factory = sync_playwright
            controller = self._factory()
            self._runtime = controller.start()
            logger.info("Playwright iniciado na thread proprietária.")
            options: dict[str, Any] = {
                "headless": False,
                "slow_mo": self.config.action_delay_ms,
                "accept_downloads": True,
                "downloads_path": str(self.config.download_temp_dir),
                "timeout": self.config.page_timeout_seconds * 1000,
                "args": [
                    "--disable-background-timer-throttling",
                    "--disable-backgrounding-occluded-windows",
                    "--disable-renderer-backgrounding",
                ],
            }
            if self.config.browser in {"chrome", "msedge"}:
                options["channel"] = self.config.browser
            self._context = self._runtime.chromium.launch_persistent_context(
                str(self.config.user_data_dir),
                **options,
            )
            timeout = self.config.page_timeout_seconds * 1000
            self._context.set_default_timeout(timeout)
            self._context.set_default_navigation_timeout(timeout)
            self._context.on("close", self._mark_closed)
            self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
            self._page.on("framenavigated", self._record_navigation)
            self._closed = False
            self._window_minimized = False
            logger.info("Navegador visível aberto com perfil local dedicado.")
            return self._page
        except Exception as exc:
            self.close()
            raise PortalBrowserError(
                "Não foi possível abrir o navegador. Verifique a instalação do Chromium."
            ) from exc

    def open_portal(self) -> Any:
        self._assert_owner_thread()
        page = self.open()
        try:
            page.goto(
                self.config.base_url,
                wait_until="domcontentloaded",
                timeout=self.config.page_timeout_seconds * 1000,
            )
        except Exception as exc:
            raise PortalNavigationError(
                "Não foi possível acessar o portal. Nenhum dado de sessão foi registrado."
            ) from exc
        logger.info("Portal aberto para autenticação manual.")
        self._record_navigation(page)
        return page

    def open_inspector(self) -> None:
        """Pause in Playwright Inspector without collecting page contents."""
        self._assert_owner_thread()
        page = self.page
        if page is None:
            raise PortalBrowserError("Abra o portal antes de iniciar a inspeção.")
        page.pause()

    def minimize(self) -> bool:
        """Minimize the dedicated Chromium window while keeping its session alive."""
        self._assert_owner_thread()
        if self._window_minimized:
            return True
        changed = self._set_window_state("minimized")
        if changed:
            self._window_minimized = True
            logger.info("Navegador minimizado após a autenticação manual.")
        return changed

    def restore(self) -> bool:
        """Restore the portal window when the operator must act in it."""
        self._assert_owner_thread()
        if not self._window_minimized:
            return True
        changed = self._set_window_state("normal")
        if changed:
            self._window_minimized = False
            logger.info("Navegador restaurado para ação manual.")
        return changed

    def clear_session(self) -> None:
        self._assert_owner_thread()
        if self.is_open:
            raise PortalBrowserError("Feche o portal antes de limpar a sessão.")
        self._guard.clear()

    def close(self) -> None:
        self._assert_owner_thread()
        context = self._context
        runtime = self._runtime
        self._context = None
        self._runtime = None
        self._page = None
        try:
            if context is not None:
                context.close()
        except Exception:
            logger.warning("O navegador já estava fechado.")
        finally:
            try:
                if runtime is not None:
                    runtime.stop()
            finally:
                self._guard.release()
                self._closed = True
                self._window_minimized = False

    def _mark_closed(self, *args: Any) -> None:
        self._closed = True
        logger.info("Navegador fechado.")

    def _record_navigation(self, frame: Any) -> None:
        """Record only the hostname of main-frame navigations."""
        if getattr(frame, "parent_frame", None) is not None:
            return
        host = (urlsplit(str(getattr(frame, "url", ""))).hostname or "").lower().rstrip(".")
        if not host:
            return
        self._observed_hosts.add(host)
        if self.config.is_host_allowed(host):
            logger.info("Navegação observada em domínio permitido: %s", host)
        else:
            logger.warning(
                "Navegação pausada em domínio ainda não autorizado: %s",
                host,
            )

    def _set_window_state(self, state: str) -> bool:
        page = self.page
        context = self._context
        if page is None or context is None:
            return False
        session = None
        try:
            session = context.new_cdp_session(page)
            window = session.send("Browser.getWindowForTarget")
            window_id = window.get("windowId") if isinstance(window, dict) else None
            if window_id is None:
                return False
            session.send(
                "Browser.setWindowBounds",
                {"windowId": window_id, "bounds": {"windowState": state}},
            )
            return True
        except Exception as exc:
            logger.warning(
                "Não foi possível alterar o estado da janela do navegador (%s).",
                type(exc).__name__,
            )
            return False
        finally:
            if session is not None:
                try:
                    session.detach()
                except Exception:
                    pass

    def _assert_owner_thread(self) -> None:
        if threading.get_ident() != self._owner_thread_id:
            raise PortalBrowserError(
                "O navegador só pode ser usado na thread em que o Playwright foi criado."
            )

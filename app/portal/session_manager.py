"""Manual login coordination and bounded authentication polling."""

from __future__ import annotations

import time
from collections.abc import Callable

from app.domain.enums import PortalStatus
from app.portal.browser_manager import BrowserManager
from app.portal.exceptions import (
    PortalAuthenticationCancelled,
    PortalAuthenticationTimeout,
    PortalSessionError,
)
from app.portal.models import PortalStateSnapshot
from app.portal.state_detector import PortalStateDetector


MANUAL_LOGIN_MESSAGE = (
    "Faça login e selecione o certificado no navegador. "
    "Resolva qualquer verificação apresentada pelo portal."
)


class SessionManager:
    def __init__(self, browser: BrowserManager, detector: PortalStateDetector):
        self.browser = browser
        self.detector = detector

    def open_for_manual_login(self) -> PortalStateSnapshot:
        snapshot = self.detector.inspect(self.browser.open_portal())
        if snapshot.status == PortalStatus.PORTAL_ERROR:
            raise PortalSessionError("O navegador está fora do domínio permitido.")
        return snapshot

    def current_state(self) -> PortalStateSnapshot:
        return self.detector.inspect(self.browser.page)

    def wait_for_authentication(
        self,
        *,
        timeout_seconds: float,
        poll_interval_seconds: float,
        cancel_check: Callable[[], bool] | None = None,
        on_state_change: Callable[[PortalStateSnapshot], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> PortalStateSnapshot:
        """Poll without credentials and stop on success, cancellation or timeout.

        This synchronous helper is used only by the command-line POC. The desktop
        uses a QTimer in its Playwright worker thread so the Qt UI remains responsive.
        """
        started_at = monotonic()
        previous: PortalStateSnapshot | None = None
        while True:
            if cancel_check is not None and cancel_check():
                raise PortalAuthenticationCancelled("Autenticação cancelada pelo operador.")

            snapshot = self.current_state()
            if previous is None or snapshot != previous:
                if on_state_change is not None:
                    on_state_change(snapshot)
                previous = snapshot

            if snapshot.status == PortalStatus.AUTHENTICATED_DASHBOARD:
                return snapshot
            if snapshot.status == PortalStatus.SESSION_EXPIRED:
                raise PortalSessionError("A sessão expirou. Faça o login manual novamente.")
            if snapshot.status == PortalStatus.CLOSED:
                raise PortalSessionError("O navegador foi fechado durante a autenticação.")
            if monotonic() - started_at >= timeout_seconds:
                raise PortalAuthenticationTimeout(
                    "Tempo limite atingido enquanto aguardava o login manual."
                )
            sleep(poll_interval_seconds)

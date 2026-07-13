"""Manual login coordination without credentials or DOM guesses."""

from __future__ import annotations

from app.domain.enums import PortalStatus
from app.portal.browser_manager import BrowserManager
from app.portal.exceptions import PortalSessionError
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

    def confirm_operator_login(self) -> PortalStateSnapshot:
        """Record explicit human confirmation until real evidence is validated."""
        snapshot = self.detector.inspect(self.browser.page, operator_confirmed=True)
        if snapshot.status == PortalStatus.CLOSED:
            raise PortalSessionError("Abra o portal para começar.")
        if snapshot.status == PortalStatus.PORTAL_ERROR:
            raise PortalSessionError("A página atual está fora do domínio permitido.")
        return snapshot

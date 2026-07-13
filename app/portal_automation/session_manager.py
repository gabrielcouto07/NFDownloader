"""Operator-controlled authentication flow for the portal POC."""

from __future__ import annotations

from collections.abc import Callable

from app.portal_automation.browser_manager import BrowserManager
from app.portal_automation.exceptions import PortalSessionError
from app.portal_automation.models import PortalSessionState, PortalStateSnapshot
from app.portal_automation.portal_state_detector import PortalStateDetector


MANUAL_LOGIN_MESSAGE = (
    "Conclua a autenticação ou verificação no navegador e depois clique em Continuar."
)


class SessionManager:
    """Wait for manual login without reading or submitting credentials."""

    def __init__(self, browser_manager: BrowserManager, detector: PortalStateDetector):
        self.browser_manager = browser_manager
        self.detector = detector

    def open_for_manual_login(self) -> PortalStateSnapshot:
        """Navigate to the configured domain and enter the waiting state."""
        page = self.browser_manager.navigate_to_portal()
        snapshot = self.detector.inspect(page)
        if snapshot.state == PortalSessionState.OUTSIDE_ALLOWED_DOMAIN:
            raise PortalSessionError(
                "O navegador saiu do dominio permitido antes da autenticacao."
            )
        return snapshot

    def wait_for_operator_confirmation(
        self,
        *,
        input_func: Callable[[str], str] = input,
        output_func: Callable[[str], None] = print,
    ) -> PortalStateSnapshot:
        """Pause for the operator and record only their explicit confirmation."""
        output_func(MANUAL_LOGIN_MESSAGE)
        input_func("Volte a este terminal e pressione ENTER para Continuar: ")

        snapshot = self.detector.inspect(
            self.browser_manager.page,
            manual_login_confirmed=True,
        )
        if snapshot.state == PortalSessionState.BROWSER_CLOSED:
            raise PortalSessionError("O navegador foi fechado antes da confirmacao do login.")
        if snapshot.state == PortalSessionState.OUTSIDE_ALLOWED_DOMAIN:
            raise PortalSessionError(
                "A pagina atual esta fora dos dominios permitidos; a sessao nao foi confirmada."
            )
        if snapshot.state != PortalSessionState.AUTHENTICATED:
            raise PortalSessionError("A autenticacao manual nao foi confirmada.")
        return snapshot

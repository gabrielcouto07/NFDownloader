"""Controlled browser and manual-login POC for the national NFS-e portal."""

from app.portal_automation.browser_manager import BrowserManager
from app.portal_automation.models import (
    PortalBrowserConfig,
    PortalSessionState,
    PortalStateSnapshot,
)
from app.portal_automation.portal_state_detector import PortalStateDetector
from app.portal_automation.session_manager import MANUAL_LOGIN_MESSAGE, SessionManager

__all__ = [
    "BrowserManager",
    "MANUAL_LOGIN_MESSAGE",
    "PortalBrowserConfig",
    "PortalSessionState",
    "PortalStateDetector",
    "PortalStateSnapshot",
    "SessionManager",
]

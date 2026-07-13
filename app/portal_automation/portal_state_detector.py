"""Conservative session-state detection for the selector-free POC."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from app.portal_automation.models import PortalSessionState, PortalStateSnapshot


class PortalStateDetector:
    """Detect only states supported by browser state and operator confirmation."""

    def __init__(self, allowed_hosts: tuple[str, ...]):
        self.allowed_hosts = tuple(host.lower().rstrip(".") for host in allowed_hosts)

    def inspect(
        self,
        page: Any | None,
        *,
        manual_login_confirmed: bool = False,
    ) -> PortalStateSnapshot:
        """Return a non-sensitive snapshot without DOM heuristics or cookies."""
        if page is None or page.is_closed():
            return PortalStateSnapshot(
                state=PortalSessionState.BROWSER_CLOSED,
                host=None,
                evidence="browser_closed",
            )

        host = (urlsplit(str(page.url)).hostname or "").lower().rstrip(".")
        if not self._is_allowed_host(host):
            return PortalStateSnapshot(
                state=PortalSessionState.OUTSIDE_ALLOWED_DOMAIN,
                host=host or None,
                evidence="host_validation",
            )
        if manual_login_confirmed:
            return PortalStateSnapshot(
                state=PortalSessionState.AUTHENTICATED,
                host=host,
                evidence="operator_confirmation",
            )
        return PortalStateSnapshot(
            state=PortalSessionState.WAITING_FOR_LOGIN,
            host=host,
            evidence="manual_login_required",
        )

    def _is_allowed_host(self, host: str) -> bool:
        return bool(host) and any(
            host == allowed or host.endswith(f".{allowed}")
            for allowed in self.allowed_hosts
        )

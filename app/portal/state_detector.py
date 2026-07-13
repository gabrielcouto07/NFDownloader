"""Conservative state detection until real selectors are validated."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from app.domain.enums import PortalStatus
from app.portal.models import PortalStateSnapshot


class PortalStateDetector:
    def __init__(self, allowed_hosts: tuple[str, ...]):
        self.allowed_hosts = tuple(item.lower().rstrip(".") for item in allowed_hosts)

    def inspect(
        self,
        page: Any | None,
        *,
        operator_confirmed: bool = False,
    ) -> PortalStateSnapshot:
        if page is None or page.is_closed():
            return PortalStateSnapshot(PortalStatus.CLOSED, None, "browser_closed")

        parsed = urlsplit(str(page.url))
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            return PortalStateSnapshot(PortalStatus.OPEN, None, "browser_open")
        if host not in self.allowed_hosts:
            return PortalStateSnapshot(PortalStatus.PORTAL_ERROR, host, "unrecognized_host")
        if "/login" in parsed.path.lower():
            return PortalStateSnapshot(PortalStatus.WAITING_LOGIN, host, "login_route")
        if operator_confirmed:
            return PortalStateSnapshot(
                PortalStatus.AUTHENTICATION_IN_PROGRESS,
                host,
                "operator_confirmation_without_validated_selector",
            )
        return PortalStateSnapshot(
            PortalStatus.AUTHENTICATION_IN_PROGRESS,
            host,
            "authenticated_evidence_not_configured",
        )

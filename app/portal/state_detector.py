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

        host = (urlsplit(str(page.url)).hostname or "").lower().rstrip(".")
        if not any(host == item or host.endswith(f".{item}") for item in self.allowed_hosts):
            return PortalStateSnapshot(PortalStatus.ERROR, host or None, "host_validation")
        if operator_confirmed:
            return PortalStateSnapshot(
                PortalStatus.AUTHENTICATED,
                host,
                "operator_confirmation",
            )
        return PortalStateSnapshot(PortalStatus.WAITING_LOGIN, host, "manual_login_required")

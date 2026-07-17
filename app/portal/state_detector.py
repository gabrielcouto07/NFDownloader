"""Detect portal state from a safe URL and structural visual evidence."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app.domain.enums import PortalStatus
from app.portal.models import PortalStateSnapshot
from app.portal.selectors import (
    AUTHENTICATED_DASHBOARD_TEXTS,
    ISSUED_NOTES_PATH,
    RECEIVED_NOTES_PATH,
)


DASHBOARD_PATH = "/emissornacional/dashboard"

LOGIN_MARKERS = (
    "Entrar com certificado digital",
    "Acessar com certificado digital",
)
CAPTCHA_MARKERS = (
    "Não sou um robô",
    "Verificação de segurança",
    "Resolva a verificação",
)
SESSION_EXPIRED_MARKERS = (
    "Sessão expirada",
    "Sua sessão expirou",
    "Sessão encerrada",
)
PORTAL_ERROR_MARKERS = (
    "Ocorreu um erro",
    "Serviço indisponível",
    "Erro inesperado",
)

_SENSITIVE_PATH_SEGMENT = re.compile(
    r"^(?:\d{6,}|[0-9a-f]{8}-[0-9a-f-]{27,}|[A-Za-z0-9_-]{32,})$",
    re.IGNORECASE,
)


def sanitize_url_for_log(url: str) -> str:
    """Drop credentials, query/fragment and redact identifier-like path segments."""
    parsed = urlsplit(str(url))
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return "about:blank" if parsed.scheme == "about" else ""
    port = f":{parsed.port}" if parsed.port else ""
    safe_segments = [
        "[redacted]" if _SENSITIVE_PATH_SEGMENT.fullmatch(item) else item
        for item in parsed.path.split("/")
    ]
    path = "/".join(safe_segments) or "/"
    return urlunsplit((parsed.scheme.lower(), f"{host}{port}", path, "", ""))


class PortalStateDetector:
    def __init__(self, allowed_hosts: tuple[str, ...]):
        self.allowed_hosts = tuple(item.lower().rstrip(".") for item in allowed_hosts)

    def inspect(self, page: Any | None) -> PortalStateSnapshot:
        if page is None or page.is_closed():
            return PortalStateSnapshot(PortalStatus.CLOSED, None, "browser_closed")

        raw_url = str(page.url)
        parsed = urlsplit(raw_url)
        host = (parsed.hostname or "").lower().rstrip(".")
        safe_url = sanitize_url_for_log(raw_url)
        if not host:
            return PortalStateSnapshot(
                PortalStatus.OPEN, None, "browser_open", safe_path=safe_url
            )

        captcha = self._visible_texts(page, CAPTCHA_MARKERS, exact=False)
        if captcha:
            return PortalStateSnapshot(
                PortalStatus.CAPTCHA_REQUIRED,
                host,
                "human_verification_visible",
                safe_path=safe_url,
                markers=("human_verification",),
            )

        expired = self._visible_texts(page, SESSION_EXPIRED_MARKERS, exact=False)
        if expired:
            return PortalStateSnapshot(
                PortalStatus.SESSION_EXPIRED,
                host,
                "session_expired_visible",
                safe_path=safe_url,
                markers=("session_expired",),
            )

        if host not in self.allowed_hosts:
            return PortalStateSnapshot(
                PortalStatus.PORTAL_ERROR,
                host,
                "unrecognized_host",
                safe_path=safe_url,
            )

        normalized_path = parsed.path.rstrip("/").casefold() or "/"
        login_controls_visible = bool(
            self._visible_texts(page, LOGIN_MARKERS, exact=True)
        ) or self._login_form_visible(page)
        if normalized_path.endswith("/login") or login_controls_visible:
            return PortalStateSnapshot(
                PortalStatus.WAITING_LOGIN,
                host,
                "login_visible",
                safe_path=safe_url,
                markers=("login",),
            )

        if normalized_path == DASHBOARD_PATH:
            markers = tuple(
                name
                for name, label in AUTHENTICATED_DASHBOARD_TEXTS.items()
                if self._visible_text(page, label, exact=True)
            )
            if markers and not login_controls_visible:
                return PortalStateSnapshot(
                    PortalStatus.AUTHENTICATED_DASHBOARD,
                    host,
                    "authenticated_dashboard_markers",
                    safe_path=safe_url,
                    markers=markers,
                )
            return PortalStateSnapshot(
                PortalStatus.LAYOUT_CHANGED,
                host,
                "dashboard_without_authenticated_marker",
                safe_path=safe_url,
            )

        if normalized_path in {
            RECEIVED_NOTES_PATH.casefold(),
            ISSUED_NOTES_PATH.casefold(),
        }:
            has_filter_fields = self._visible_css(page, "#datainicio") and self._visible_css(
                page, "#datafim"
            )
            has_table = self._visible_css(page, "table")
            if has_filter_fields and has_table:
                status = (
                    PortalStatus.RECEIVED_NOTES_PAGE
                    if normalized_path == RECEIVED_NOTES_PATH.casefold()
                    else PortalStatus.ISSUED_NOTES_PAGE
                )
                return PortalStateSnapshot(
                    status,
                    host,
                    "notes_page_structural_markers",
                    safe_path=safe_url,
                    markers=("date_filters", "results_table"),
                )
            return PortalStateSnapshot(
                PortalStatus.LAYOUT_CHANGED,
                host,
                "notes_page_without_structural_markers",
                safe_path=safe_url,
            )

        portal_error = self._visible_texts(page, PORTAL_ERROR_MARKERS, exact=False)
        if portal_error:
            return PortalStateSnapshot(
                PortalStatus.PORTAL_ERROR,
                host,
                "portal_error_visible",
                safe_path=safe_url,
                markers=("portal_error",),
            )

        return PortalStateSnapshot(
            PortalStatus.AUTHENTICATION_IN_PROGRESS,
            host,
            "authenticated_route_not_yet_confirmed",
            safe_path=safe_url,
        )

    @staticmethod
    def _visible_text(page: Any, text: str, *, exact: bool) -> bool:
        try:
            locator = page.get_by_text(text, exact=exact)
            return any(locator.nth(index).is_visible() for index in range(locator.count()))
        except Exception:
            return False

    def _visible_texts(
        self,
        page: Any,
        texts: tuple[str, ...],
        *,
        exact: bool,
    ) -> tuple[str, ...]:
        return tuple(text for text in texts if self._visible_text(page, text, exact=exact))

    @staticmethod
    def _login_form_visible(page: Any) -> bool:
        try:
            locator = page.locator(
                'form[action*="Login" i], input[type="password"], '
                '[data-page="login"]'
            )
            return any(locator.nth(index).is_visible() for index in range(locator.count()))
        except Exception:
            return False

    @staticmethod
    def _visible_css(page: Any, selector: str) -> bool:
        try:
            locator = page.locator(selector)
            return any(locator.nth(index).is_visible() for index in range(locator.count()))
        except Exception:
            return False

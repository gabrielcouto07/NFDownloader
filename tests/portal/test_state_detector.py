from __future__ import annotations

from pathlib import Path

from lxml import html

from app.domain.enums import PortalStatus
from app.portal.state_detector import PortalStateDetector, sanitize_url_for_log


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "portal"
PORTAL_HOSTS = ("www.nfse.gov.br", "nfse.gov.br")


class FixtureLocator:
    def __init__(self, elements: list[object]):
        self.elements = elements

    @property
    def first(self) -> "FixtureLocator":
        return FixtureLocator(self.elements[:1])

    def nth(self, index: int) -> "FixtureLocator":
        return FixtureLocator(self.elements[index : index + 1])

    def count(self) -> int:
        return len(self.elements)

    def is_visible(self) -> bool:
        return bool(self.elements)


class FixturePage:
    def __init__(self, fixture: str, url: str):
        self.url = url
        self.tree = html.fromstring((FIXTURES / fixture).read_text(encoding="utf-8"))

    def is_closed(self) -> bool:
        return False

    def get_by_text(self, text: str, *, exact: bool) -> FixtureLocator:
        elements = []
        for element in self.tree.iter():
            visible_text = " ".join("".join(element.itertext()).split())
            if (exact and visible_text == text) or (not exact and text in visible_text):
                elements.append(element)
        return FixtureLocator(elements)

    def locator(self, selector: str) -> FixtureLocator:
        elements = self.tree.xpath(
            "//form[contains(translate(@action, 'LOGIN', 'login'), 'login')]"
            " | //input[@type='password'] | //*[@data-page='login']"
        )
        return FixtureLocator(elements)


def detect(fixture: str, url: str):
    return PortalStateDetector(PORTAL_HOSTS).inspect(FixturePage(fixture, url))


def test_login_is_recognized_and_has_priority_over_partial_dashboard_title() -> None:
    snapshot = detect(
        "login.html",
        "https://www.nfse.gov.br/EmissorNacional/Login",
    )

    assert snapshot.status == PortalStatus.WAITING_LOGIN


def test_dashboard_without_exclusive_marker_is_not_authenticated() -> None:
    snapshot = detect(
        "dashboard_without_marker.html",
        "https://www.nfse.gov.br/EmissorNacional/Dashboard/",
    )

    assert snapshot.status == PortalStatus.LAYOUT_CHANGED


def test_dashboard_with_portal_contribuinte_marker_is_authenticated() -> None:
    snapshot = detect(
        "dashboard.html",
        "https://www.nfse.gov.br/EmissorNacional/Dashboard?return=discarded",
    )

    assert snapshot.status == PortalStatus.AUTHENTICATED_DASHBOARD
    assert "portal_contribuinte_heading" in snapshot.markers


def test_dashboard_with_my_data_marker_is_authenticated(tmp_path: Path) -> None:
    fixture = tmp_path / "my_data_only.html"
    fixture.write_text("<html><body><nav>Meus dados</nav></body></html>", encoding="utf-8")
    page = FixturePage.__new__(FixturePage)
    page.url = "https://www.nfse.gov.br/EmissorNacional/Dashboard"
    page.tree = html.fromstring(fixture.read_text(encoding="utf-8"))

    snapshot = PortalStateDetector(PORTAL_HOSTS).inspect(page)

    assert snapshot.status == PortalStatus.AUTHENTICATED_DASHBOARD
    assert snapshot.markers == ("my_data_navigation",)


def test_captcha_has_priority_over_dashboard_marker() -> None:
    snapshot = detect(
        "captcha.html",
        "https://www.nfse.gov.br/EmissorNacional/Dashboard",
    )

    assert snapshot.status == PortalStatus.CAPTCHA_REQUIRED


def test_session_expired_has_priority_over_dashboard_marker() -> None:
    snapshot = detect(
        "session_expired.html",
        "https://www.nfse.gov.br/EmissorNacional/Dashboard",
    )

    assert snapshot.status == PortalStatus.SESSION_EXPIRED


def test_sanitized_url_removes_query_fragment_credentials_and_identifier() -> None:
    sanitized = sanitize_url_for_log(
        "https://user:secret@www.nfse.gov.br/EmissorNacional/12345678901234"
        "?code=sensitive#token"
    )

    assert sanitized == (
        "https://www.nfse.gov.br/EmissorNacional/[redacted]"
    )
    assert "sensitive" not in sanitized
    assert "secret" not in sanitized

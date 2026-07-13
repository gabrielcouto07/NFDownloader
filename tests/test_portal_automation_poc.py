"""Tests for the selector-free, manual-login browser POC."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.portal_automation.browser_manager import BrowserManager
from app.portal_automation.exceptions import (
    PortalConfigurationError,
    PortalProfileError,
    PortalProfileInUseError,
    PortalSessionError,
)
from app.portal_automation.models import PortalBrowserConfig, PortalSessionState
from app.portal_automation.portal_state_detector import PortalStateDetector
from app.portal_automation.profile_guard import DedicatedProfileGuard
from app.portal_automation.session_manager import MANUAL_LOGIN_MESSAGE, SessionManager


class FakePage:
    def __init__(self) -> None:
        self.url = "about:blank"
        self.closed = False
        self.goto_calls: list[tuple[str, dict[str, object]]] = []

    def is_closed(self) -> bool:
        return self.closed

    def goto(self, url: str, **kwargs: object) -> None:
        self.goto_calls.append((url, kwargs))
        self.url = url


class FakeContext:
    def __init__(self) -> None:
        self.pages = [FakePage()]
        self.events: dict[str, object] = {}
        self.default_timeout: int | None = None
        self.navigation_timeout: int | None = None
        self.closed = False

    def set_default_timeout(self, timeout: int) -> None:
        self.default_timeout = timeout

    def set_default_navigation_timeout(self, timeout: int) -> None:
        self.navigation_timeout = timeout

    def on(self, event: str, callback: object) -> None:
        self.events[event] = callback

    def new_page(self) -> FakePage:
        page = FakePage()
        self.pages.append(page)
        return page

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for page in self.pages:
            page.closed = True
        callback = self.events.get("close")
        if callable(callback):
            callback()


class FakeChromium:
    def __init__(self, context: FakeContext) -> None:
        self.context = context
        self.launch_calls: list[tuple[str, dict[str, object]]] = []

    def launch_persistent_context(self, user_data_dir: str, **kwargs: object) -> FakeContext:
        self.launch_calls.append((user_data_dir, kwargs))
        return self.context


class FakePlaywright:
    def __init__(self, chromium: FakeChromium, controller: "FakePlaywrightController") -> None:
        self.chromium = chromium
        self.controller = controller

    def stop(self) -> None:
        self.controller.stopped = True


class FakePlaywrightController:
    def __init__(self) -> None:
        self.context = FakeContext()
        self.chromium = FakeChromium(self.context)
        self.playwright = FakePlaywright(self.chromium, self)
        self.started = False
        self.stopped = False

    def start(self) -> FakePlaywright:
        self.started = True
        return self.playwright

def make_config(tmp_path: Path, **overrides: object) -> PortalBrowserConfig:
    values: dict[str, object] = {
        "base_url": "https://portal-exemplo.nfse.gov.br/",
        "allowed_hosts": ("nfse.gov.br",),
        "user_data_dir": tmp_path / "profile",
        "download_temp_dir": tmp_path / "downloads",
        "browser": "chromium",
        "headless": False,
        "action_delay_ms": 250,
        "page_timeout_seconds": 45,
        "require_manual_login": True,
        "keep_browser_open": True,
    }
    values.update(overrides)
    return PortalBrowserConfig(**values)


def test_config_requires_visible_browser_and_manual_login(tmp_path: Path) -> None:
    with pytest.raises(PortalConfigurationError, match="HEADLESS"):
        make_config(tmp_path, headless=True).validate()

    with pytest.raises(PortalConfigurationError, match="MANUAL_LOGIN"):
        make_config(tmp_path, require_manual_login=False).validate()


@pytest.mark.parametrize(
    "base_url",
    [
        "http://portal-exemplo.nfse.gov.br/",
        "https://example.org/",
        "https://user:password@portal-exemplo.nfse.gov.br/",
        "https://portal-exemplo.nfse.gov.br/?token=secret",
    ],
)
def test_config_rejects_unsafe_or_unapproved_url(tmp_path: Path, base_url: str) -> None:
    with pytest.raises(PortalConfigurationError):
        make_config(tmp_path, base_url=base_url).validate()


def test_profile_must_be_empty_or_owned_by_application(tmp_path: Path) -> None:
    profile = tmp_path / "existing-profile"
    profile.mkdir()
    (profile / "personal-data.txt").write_text("do not use", encoding="utf-8")

    with pytest.raises(PortalProfileError, match="perfil pessoal"):
        DedicatedProfileGuard(profile).acquire()


def test_profile_lock_prevents_simultaneous_execution(tmp_path: Path) -> None:
    first = DedicatedProfileGuard(tmp_path / "profile")
    second = DedicatedProfileGuard(tmp_path / "profile")
    first.acquire()
    try:
        with pytest.raises(PortalProfileInUseError):
            second.acquire()
    finally:
        first.release()


def test_browser_uses_one_visible_persistent_context(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    controller = FakePlaywrightController()
    manager = BrowserManager(config, playwright_factory=lambda: controller)

    page = manager.navigate_to_portal()

    assert controller.started is True
    assert len(controller.chromium.launch_calls) == 1
    user_data_dir, options = controller.chromium.launch_calls[0]
    assert user_data_dir == str(config.user_data_dir)
    assert options["headless"] is False
    assert options["accept_downloads"] is True
    assert options["downloads_path"] == str(config.download_temp_dir)
    assert "channel" not in options
    assert page.goto_calls == [
        (
            config.base_url,
            {"wait_until": "domcontentloaded", "timeout": 45_000},
        )
    ]

    assert manager.close() is False
    assert manager.is_open is True
    assert manager.close(force=True) is True
    assert controller.context.closed is True
    assert controller.stopped is True


def test_session_waits_for_operator_and_uses_no_dom_selector(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    controller = FakePlaywrightController()
    manager = BrowserManager(config, playwright_factory=lambda: controller)
    session = SessionManager(manager, PortalStateDetector(config.allowed_hosts))
    messages: list[str] = []
    prompts: list[str] = []

    waiting = session.open_for_manual_login()
    authenticated = session.wait_for_operator_confirmation(
        input_func=lambda prompt: prompts.append(prompt) or "",
        output_func=messages.append,
    )

    assert waiting.state == PortalSessionState.WAITING_FOR_LOGIN
    assert authenticated.state == PortalSessionState.AUTHENTICATED
    assert authenticated.evidence == "operator_confirmation"
    assert messages == [MANUAL_LOGIN_MESSAGE]
    assert prompts == ["Volte a este terminal e pressione ENTER para Continuar: "]
    assert not hasattr(controller.context.pages[0], "locator")
    manager.close(force=True)


def test_manual_confirmation_is_rejected_outside_allowed_domain(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    controller = FakePlaywrightController()
    manager = BrowserManager(config, playwright_factory=lambda: controller)
    manager.open()
    controller.context.pages[0].url = "https://example.org/login"
    session = SessionManager(manager, PortalStateDetector(config.allowed_hosts))

    with pytest.raises(PortalSessionError, match="fora dos dominios"):
        session.wait_for_operator_confirmation(input_func=lambda prompt: "")
    manager.close(force=True)


def test_new_browser_package_has_no_legacy_distribution_cursor_dependency() -> None:
    package_dir = Path(__file__).resolve().parents[1] / "app" / "portal_automation"
    source = "\n".join(
        path.read_text(encoding="utf-8").lower()
        for path in package_dir.glob("*.py")
    )
    prohibited_fragments = (
        "next_" + "nsu",
        "last_" + "nsu",
        "/" + "dfe/",
        "nfse_" + "api_token",
        "cert_" + "password",
    )

    assert all(fragment not in source for fragment in prohibited_fragments)

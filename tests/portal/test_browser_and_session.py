from __future__ import annotations

from pathlib import Path
import threading

import pytest

from app.domain.enums import PortalStatus
from app.portal.browser_manager import BrowserManager
from app.portal.exceptions import PortalConfigurationError, PortalProfileError, PortalProfileInUseError
from app.portal.models import PortalBrowserConfig
from app.portal.profile_guard import DedicatedProfileGuard
from app.portal.session_manager import SessionManager
from app.portal.state_detector import PortalStateDetector


class FakePage:
    def __init__(self) -> None:
        self.url = "about:blank"
        self.closed = False
        self.goto_calls: list[tuple[str, dict[str, object]]] = []
        self.pause_calls = 0
        self.events: dict[str, object] = {}
        self.texts: set[str] = set()

    def is_closed(self) -> bool:
        return self.closed

    def goto(self, url: str, **kwargs: object) -> None:
        self.url = url
        self.goto_calls.append((url, kwargs))
        callback = self.events.get("framenavigated")
        if callable(callback):
            callback(self)

    def on(self, event: str, callback: object) -> None:
        self.events[event] = callback

    def pause(self) -> None:
        self.pause_calls += 1

    def get_by_text(self, text: str, *, exact: bool):
        return FakeLocator(text in self.texts)

    def locator(self, selector: str):
        return FakeLocator(False)


class FakeLocator:
    def __init__(self, visible: bool):
        self.visible = visible

    @property
    def first(self):
        return self

    def nth(self, index: int):
        return self if index == 0 else FakeLocator(False)

    def count(self) -> int:
        return int(self.visible)

    def is_visible(self) -> bool:
        return self.visible


class FakeContext:
    def __init__(self) -> None:
        self.pages = [FakePage()]
        self.events: dict[str, object] = {}
        self.closed = False
        self.cdp = FakeCdpSession()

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

    def new_cdp_session(self, page: FakePage):
        assert page in self.pages
        return self.cdp

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for page in self.pages:
            page.closed = True
        callback = self.events.get("close")
        if callable(callback):
            callback()


class FakeCdpSession:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object | None]] = []
        self.detached = 0

    def send(self, method: str, params: object | None = None):
        self.calls.append((method, params))
        if method == "Browser.getWindowForTarget":
            return {"windowId": 7}
        return {}

    def detach(self) -> None:
        self.detached += 1


class FakeChromium:
    def __init__(self, context: FakeContext) -> None:
        self.context = context
        self.calls: list[tuple[str, dict[str, object]]] = []

    def launch_persistent_context(self, path: str, **kwargs: object) -> FakeContext:
        self.calls.append((path, kwargs))
        return self.context


class FakeRuntime:
    def __init__(self) -> None:
        self.context = FakeContext()
        self.chromium = FakeChromium(self.context)
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True


class FakeController:
    def __init__(self, runtime: FakeRuntime) -> None:
        self.runtime = runtime

    def start(self) -> FakeRuntime:
        return self.runtime


def config(tmp_path: Path, **overrides: object) -> PortalBrowserConfig:
    values: dict[str, object] = {
        "automation_enabled": True,
        "base_url": "https://portal-exemplo.nfse.gov.br/EmissorNacional/Login",
        "allowed_hosts": ("portal-exemplo.nfse.gov.br",),
        "user_data_dir": tmp_path / "profile",
        "download_temp_dir": tmp_path / "downloads",
        "diagnostics_dir": tmp_path / "diagnostics",
        "headless": False,
        "action_delay_ms": 0,
        "page_timeout_seconds": 30,
        "download_timeout_seconds": 120,
        "max_download_retries": 2,
        "max_period_days": 30,
        "require_manual_login": True,
        "keep_browser_open": True,
    }
    values.update(overrides)
    return PortalBrowserConfig(**values)


def test_browser_is_visible_persistent_and_closes_cleanly(tmp_path: Path) -> None:
    browser_config = config(tmp_path)
    runtime = FakeRuntime()
    browser = BrowserManager(
        browser_config,
        playwright_factory=lambda: FakeController(runtime),
    )

    page = browser.open_portal()

    path, options = runtime.chromium.calls[0]
    assert path == str(browser_config.user_data_dir)
    assert options["headless"] is False
    assert options["accept_downloads"] is True
    assert page.goto_calls[0][0] == browser_config.base_url
    browser.close()
    assert runtime.context.closed is True
    assert runtime.stopped is True


def test_browser_minimizes_after_login_and_can_be_restored(tmp_path: Path) -> None:
    runtime = FakeRuntime()
    browser = BrowserManager(
        config(tmp_path),
        playwright_factory=lambda: FakeController(runtime),
    )
    browser.open_portal()

    assert browser.minimize() is True
    assert browser.restore() is True

    bounds = [
        params
        for method, params in runtime.context.cdp.calls
        if method == "Browser.setWindowBounds"
    ]
    assert bounds == [
        {"windowId": 7, "bounds": {"windowState": "minimized"}},
        {"windowId": 7, "bounds": {"windowState": "normal"}},
    ]
    browser.close()


def test_login_remains_manual_and_dashboard_requires_structural_evidence(tmp_path: Path) -> None:
    browser_config = config(tmp_path)
    runtime = FakeRuntime()
    browser = BrowserManager(
        browser_config,
        playwright_factory=lambda: FakeController(runtime),
    )
    session = SessionManager(browser, PortalStateDetector(browser_config.allowed_hosts))

    waiting = session.open_for_manual_login()
    runtime.context.pages[0].url = "https://portal-exemplo.nfse.gov.br/EmissorNacional/Dashboard"
    runtime.context.pages[0].texts.add("PORTAL CONTRIBUINTE")
    confirmed = session.current_state()

    assert waiting.status == PortalStatus.WAITING_LOGIN
    assert confirmed.status == PortalStatus.AUTHENTICATED_DASHBOARD
    assert confirmed.evidence == "authenticated_dashboard_markers"
    assert not hasattr(runtime.context.pages[0], "fill")
    browser.close()


def test_inspector_is_explicit_and_does_not_collect_page_data(tmp_path: Path) -> None:
    browser_config = config(tmp_path)
    runtime = FakeRuntime()
    browser = BrowserManager(
        browser_config,
        playwright_factory=lambda: FakeController(runtime),
    )
    browser.open()

    browser.open_inspector()

    assert runtime.context.pages[0].pause_calls == 1
    browser.close()


def test_unsafe_configuration_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(PortalConfigurationError):
        config(tmp_path, automation_enabled=False).validate()
    with pytest.raises(PortalConfigurationError):
        config(tmp_path, headless=True).validate()
    with pytest.raises(PortalConfigurationError):
        config(tmp_path, require_manual_login=False).validate()
    with pytest.raises(PortalConfigurationError):
        config(tmp_path, base_url="https://example.org/").validate()
    with pytest.raises(PortalConfigurationError):
        config(tmp_path, base_url="https://portal-exemplo.nfse.gov.br/?secret=x").validate()


def test_allowed_hosts_are_explicit_not_wildcard_subdomains(tmp_path: Path) -> None:
    browser_config = config(tmp_path)

    assert browser_config.is_host_allowed("portal-exemplo.nfse.gov.br") is True
    assert browser_config.is_host_allowed("outro.nfse.gov.br") is False


def test_browser_records_only_observed_hostname(tmp_path: Path) -> None:
    browser_config = config(tmp_path)
    runtime = FakeRuntime()
    browser = BrowserManager(
        browser_config,
        playwright_factory=lambda: FakeController(runtime),
    )

    browser.open_portal()

    assert browser.observed_hosts == ("portal-exemplo.nfse.gov.br",)
    browser.close()


def test_browser_rejects_playwright_access_from_another_thread(tmp_path: Path) -> None:
    browser = BrowserManager(config(tmp_path))
    errors = []

    def read_page() -> None:
        try:
            _ = browser.page
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=read_page)
    thread.start()
    thread.join()

    assert len(errors) == 1
    assert "thread" in str(errors[0]).lower()


def test_profile_rejects_personal_data_and_concurrent_use(tmp_path: Path) -> None:
    personal = tmp_path / "personal"
    personal.mkdir()
    (personal / "History").write_text("browser data", encoding="utf-8")
    with pytest.raises(PortalProfileError):
        DedicatedProfileGuard(personal).acquire()

    first = DedicatedProfileGuard(tmp_path / "dedicated")
    second = DedicatedProfileGuard(tmp_path / "dedicated")
    first.acquire()
    try:
        with pytest.raises(PortalProfileInUseError):
            second.acquire()
    finally:
        first.release()


def test_profile_can_be_cleared_only_when_marked(tmp_path: Path) -> None:
    guard = DedicatedProfileGuard(tmp_path / "dedicated")
    guard.acquire()
    guard.release()
    (guard.profile_dir / "session-data").write_text("local", encoding="utf-8")

    guard.clear()

    assert guard.profile_dir.exists() is False


def test_profile_created_by_poc_is_migrated_without_accepting_personal_profile(tmp_path: Path) -> None:
    profile = tmp_path / "legacy-poc-profile"
    profile.mkdir()
    (profile / ".nfdownloader-profile").write_text("owned", encoding="utf-8")
    (profile / "Default").mkdir()
    guard = DedicatedProfileGuard(profile)

    guard.acquire()
    guard.release()

    assert (profile / ".fiscal-downloader-profile").is_file()

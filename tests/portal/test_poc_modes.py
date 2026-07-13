from __future__ import annotations

import ast
from pathlib import Path

from app.domain.enums import PortalStatus
from app.portal.models import PortalStateSnapshot
from scripts import run_portal_poc


class FakeBrowser:
    instances: list["FakeBrowser"] = []

    def __init__(self, config):
        self.config = config
        self.page = object()
        self.observed_hosts = ("www.nfse.gov.br",)
        self.inspector_calls = 0
        self.closed = False
        self.instances.append(self)

    def open_inspector(self) -> None:
        self.inspector_calls += 1

    def close(self) -> None:
        self.closed = True


class FakeSession:
    def __init__(self, browser, detector):
        self.browser = browser

    def open_for_manual_login(self):
        return PortalStateSnapshot(PortalStatus.WAITING_LOGIN, "www.nfse.gov.br", "login")

    def current_state(self):
        return authenticated_snapshot()

    def wait_for_authentication(self, **kwargs):
        kwargs["on_state_change"](authenticated_snapshot())
        return authenticated_snapshot()


def authenticated_snapshot() -> PortalStateSnapshot:
    return PortalStateSnapshot(
        PortalStatus.AUTHENTICATED_DASHBOARD,
        "www.nfse.gov.br",
        "authenticated_dashboard_markers",
        "https://www.nfse.gov.br/EmissorNacional/Dashboard",
        ("portal_contribuinte_heading",),
    )


def configure_fakes(monkeypatch, tmp_path: Path) -> None:
    FakeBrowser.instances.clear()
    monkeypatch.setattr(run_portal_poc, "BrowserManager", FakeBrowser)
    monkeypatch.setattr(run_portal_poc, "SessionManager", FakeSession)
    monkeypatch.setattr(
        run_portal_poc,
        "write_inspection_checklist",
        lambda *args, **kwargs: tmp_path / "checklist.json",
    )
    monkeypatch.setattr(
        run_portal_poc,
        "write_safe_runtime_inventory",
        lambda *args, **kwargs: tmp_path / "inventory.json",
    )


def test_inspection_mode_pauses_explicitly_and_resumes_detection(
    monkeypatch, tmp_path, capsys
) -> None:
    configure_fakes(monkeypatch, tmp_path)

    assert run_portal_poc.run(["--inspect"]) == 0

    browser = FakeBrowser.instances[0]
    output = capsys.readouterr().out
    assert browser.inspector_calls == 1
    assert "Execução pausada pelo Playwright Inspector. Clique em Resume para continuar." in output
    assert "Estado detectado: Autenticado" in output


def test_normal_mode_never_opens_inspector(monkeypatch, tmp_path) -> None:
    configure_fakes(monkeypatch, tmp_path)

    assert run_portal_poc.run([]) == 0

    assert FakeBrowser.instances[0].inspector_calls == 0


def test_poc_has_no_input_controlling_either_mode() -> None:
    source_path = Path(run_portal_poc.__file__)
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "input"
    ]

    assert calls == []

from __future__ import annotations

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_desktop_application_enters_event_loop_before_returning() -> None:
    source = (ROOT / "app" / "desktop" / "application.py").read_text(encoding="utf-8")

    assert "return application.exec()" in source
    assert "QApplication.quit" not in source
    assert "QCoreApplication.quit" not in source


def test_run_desktop_delegates_to_main_without_early_shutdown() -> None:
    source_path = ROOT / "scripts" / "run_desktop.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    calls_main = any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "main"
        for node in ast.walk(tree)
    )

    assert calls_main is True
    assert "close()" not in source_path.read_text(encoding="utf-8")


def test_windows_launcher_keeps_console_after_error() -> None:
    source = (ROOT / "run_desktop.bat").read_text(encoding="utf-8").lower()

    assert "call \"%cd%\\venv\\scripts\\activate.bat\"" in source
    assert "if errorlevel 1 pause" in source

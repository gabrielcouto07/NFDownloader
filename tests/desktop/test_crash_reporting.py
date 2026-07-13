from __future__ import annotations

import sys
import threading
from pathlib import Path

from app.desktop import crash_reporting


def test_diagnostic_sanitizer_removes_sensitive_values() -> None:
    value = (
        "Traceback URL=https://www.nfse.gov.br/EmissorNacional/Dashboard?code=secret "
        "Authorization=Bearer-token CNPJ=009020873000130 user@example.com"
    )

    sanitized = crash_reporting.sanitize_diagnostic_text(value)

    assert "code=secret" not in sanitized
    assert "Bearer-token" not in sanitized
    assert "009020873000130" not in sanitized
    assert "user@example.com" not in sanitized
    assert "Dashboard" in sanitized


def test_worker_exception_is_logged_with_sanitized_traceback(tmp_path: Path, caplog) -> None:
    try:
        raise RuntimeError("CNPJ=009020873000130 token=secret")
    except RuntimeError as exc:
        with caplog.at_level("ERROR", logger="app.desktop.crash_reporting"):
            details = crash_reporting.log_worker_exception("test_worker", exc)

    assert "009020873000130" not in details
    assert "secret" not in details
    assert "test_worker" in caplog.text


def test_global_handlers_install_system_and_thread_hooks(qapp, tmp_path: Path) -> None:
    old_system = sys.excepthook
    old_thread = threading.excepthook
    try:
        crash_reporting.install_global_exception_handlers(
            qapp,
            tmp_path / "logs" / "desktop_crash.log",
        )
        assert sys.excepthook != old_system
        assert threading.excepthook != old_thread
    finally:
        sys.excepthook = old_system
        threading.excepthook = old_thread

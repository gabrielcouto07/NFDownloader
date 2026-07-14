from pathlib import Path
import re


def test_active_code_has_no_removed_search_heuristics() -> None:
    root = Path(__file__).resolve().parents[1]
    active_files = [
        *sorted((root / "app").rglob("*.py")),
        *sorted((root / "scripts").rglob("*.py")),
    ]
    source = "\n".join(path.read_text(encoding="utf-8").lower() for path in active_files)
    prohibited = (
        "nfse" + "cursorstate",
        "year_base_" + "nsu_hints",
        "search_expansion_" + "offsets",
        "historical_" + "recovery",
        "binary search",
        "smart search",
        "cert_" + "password",
    )

    assert all(item not in source for item in prohibited)


def test_active_code_does_not_import_removed_server_or_client() -> None:
    root = Path(__file__).resolve().parents[1]
    source = "\n".join(
        path.read_text(encoding="utf-8").lower()
        for path in (root / "app").rglob("*.py")
    )

    assert "fastapi" not in source
    assert "uvicorn" not in source
    assert "app.clients" not in source
    assert "sync_worker" not in source
    assert "import cryptography" not in source
    assert ".pfx" not in source


def test_normal_desktop_flow_has_no_browser_or_visible_cursor() -> None:
    root = Path(__file__).resolve().parents[1]
    normal_files = (
        root / "app" / "desktop" / "application.py",
        root / "app" / "desktop" / "catalog_window.py",
        root / "app" / "desktop" / "catalog_controller.py",
    )
    source = "\n".join(path.read_text(encoding="utf-8").lower() for path in normal_files)

    assert "playwright" not in source
    assert "app.portal" not in source
    assert "abrir portal" not in source
    assert "captcha" not in source
    window_source = (root / "app" / "desktop" / "catalog_window.py").read_text(
        encoding="utf-8"
    ).lower()
    assert re.search(r"\bnsu\b", window_source) is None


def test_server_packages_are_not_runtime_requirements() -> None:
    root = Path(__file__).resolve().parents[1]
    requirements = (root / "requirements.txt").read_text(encoding="utf-8").lower()

    assert "fastapi" not in requirements
    assert "uvicorn" not in requirements
    assert "jinja" not in requirements
    assert "playwright" not in requirements

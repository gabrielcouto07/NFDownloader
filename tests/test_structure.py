from pathlib import Path


def test_active_code_has_no_removed_architecture_identifiers() -> None:
    root = Path(__file__).resolve().parents[1]
    active_files = [
        *sorted((root / "app").rglob("*.py")),
        *sorted((root / "scripts").rglob("*.py")),
    ]
    source = "\n".join(path.read_text(encoding="utf-8").lower() for path in active_files)
    prohibited = (
        "next_" + "nsu",
        "last_" + "nsu",
        "nfse" + "cursorstate",
        "year_base_" + "nsu_hints",
        "search_expansion_" + "offsets",
        "historical_" + "recovery",
        "/" + "dfe/",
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
    assert "cryptography" not in source
    assert ".pfx" not in source


def test_server_packages_are_not_runtime_requirements() -> None:
    root = Path(__file__).resolve().parents[1]
    requirements = (root / "requirements.txt").read_text(encoding="utf-8").lower()

    assert "fastapi" not in requirements
    assert "uvicorn" not in requirements
    assert "jinja" not in requirements

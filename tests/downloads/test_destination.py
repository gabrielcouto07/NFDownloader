from pathlib import Path

from app.downloads.destination import is_supported_destination, validate_writable_destination


def test_local_destination_is_created_and_write_test_is_removed(tmp_path: Path) -> None:
    destination = tmp_path / "chosen"

    result = validate_writable_destination(destination)

    assert result.valid is True
    assert result.path == destination.resolve()
    assert list(destination.iterdir()) == []


def test_file_is_rejected_as_destination(tmp_path: Path) -> None:
    file_path = tmp_path / "file.txt"
    file_path.write_text("x", encoding="utf-8")

    result = validate_writable_destination(file_path, create=False)

    assert result.valid is False


def test_unc_syntax_is_supported_when_share_is_reachable() -> None:
    assert is_supported_destination(r"\\server\share\fiscal") is True


def test_destination_without_write_permission_is_rejected(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        "app.downloads.destination.tempfile.mkstemp",
        lambda *args, **kwargs: (_ for _ in ()).throw(PermissionError()),
    )

    result = validate_writable_destination(tmp_path)

    assert result.valid is False
    assert "não permite gravação" in result.message

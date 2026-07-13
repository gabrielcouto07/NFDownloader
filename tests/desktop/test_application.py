from pathlib import Path

from app.desktop.application import ApplicationLock


def test_application_lock_blocks_second_instance(tmp_path: Path) -> None:
    first = ApplicationLock(tmp_path / "application.lock")
    second = ApplicationLock(tmp_path / "application.lock")

    assert first.acquire() is True
    try:
        assert second.acquire() is False
    finally:
        first.release()


def test_desktop_import_does_not_require_web_server() -> None:
    import app.desktop.application as application

    assert callable(application.run_application)

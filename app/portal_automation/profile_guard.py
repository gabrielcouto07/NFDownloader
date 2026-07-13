"""Exclusive guard for the dedicated, local Playwright profile."""

from __future__ import annotations

import os
from pathlib import Path
from typing import BinaryIO

from app.portal_automation.exceptions import PortalProfileError, PortalProfileInUseError


PROFILE_MARKER = ".nfdownloader-profile"
PROFILE_LOCK = ".nfdownloader-profile.lock"


def _is_remote_path(path: Path) -> bool:
    """Return whether a path is UNC or resides on a Windows network drive."""
    raw_path = str(path)
    if raw_path.startswith(("\\\\", "//")):
        return True

    if os.name != "nt" or not path.anchor:
        return False

    try:
        import ctypes

        drive_remote = 4
        return ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == drive_remote
    except (AttributeError, OSError):
        return False


class DedicatedProfileGuard:
    """Validate profile ownership and hold an OS-level exclusive lock."""

    def __init__(self, profile_dir: Path):
        self.profile_dir = profile_dir.resolve()
        self._lock_handle: BinaryIO | None = None

    def acquire(self) -> None:
        """Prepare the dedicated directory and prevent concurrent use."""
        if self._lock_handle is not None:
            return
        if _is_remote_path(self.profile_dir):
            raise PortalProfileError(
                "PORTAL_USER_DATA_DIR deve apontar para um disco local, nunca para a rede."
            )

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        marker_path = self.profile_dir / PROFILE_MARKER
        existing_entries = {
            entry.name
            for entry in self.profile_dir.iterdir()
            if entry.name not in {PROFILE_MARKER, PROFILE_LOCK}
        }
        if existing_entries and not marker_path.is_file():
            raise PortalProfileError(
                "O diretorio configurado ja contem dados e nao foi criado por esta aplicacao. "
                "Escolha uma pasta vazia e dedicada; nao use seu perfil pessoal."
            )

        if not marker_path.exists():
            marker_path.write_text(
                "Perfil dedicado ao Fiscal Downloader. Nao usar para navegacao pessoal.\n",
                encoding="utf-8",
            )

        lock_path = self.profile_dir / PROFILE_LOCK
        handle = lock_path.open("a+b")
        if lock_path.stat().st_size == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)

        try:
            self._lock(handle)
        except (OSError, BlockingIOError) as exc:
            handle.close()
            raise PortalProfileInUseError(
                "O perfil dedicado ja esta em uso por outra execucao da automacao."
            ) from exc
        self._lock_handle = handle

    def release(self) -> None:
        """Release the process lock without deleting the persistent profile."""
        handle = self._lock_handle
        if handle is None:
            return
        try:
            handle.seek(0)
            self._unlock(handle)
        finally:
            handle.close()
            self._lock_handle = None

    @staticmethod
    def _lock(handle: BinaryIO) -> None:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return

        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    @staticmethod
    def _unlock(handle: BinaryIO) -> None:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            return

        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def __enter__(self) -> "DedicatedProfileGuard":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.release()

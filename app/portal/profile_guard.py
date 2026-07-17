"""Exclusive ownership of the dedicated local browser profile."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import BinaryIO

from app.portal.exceptions import PortalProfileError, PortalProfileInUseError


PROFILE_MARKER = ".fiscal-downloader-profile"
LEGACY_PROFILE_MARKER = ".nfdownloader-profile"
PROFILE_LOCK = ".fiscal-downloader-profile.lock"


def is_remote_path(path: Path) -> bool:
    raw = str(path)
    if raw.startswith(("\\\\", "//")):
        return True
    if os.name != "nt" or not path.anchor:
        return False
    try:
        import ctypes

        return ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 4
    except (AttributeError, OSError):
        return False


class DedicatedProfileGuard:
    def __init__(self, profile_dir: Path):
        self.profile_dir = profile_dir.resolve()
        self._handle: BinaryIO | None = None

    def acquire(self) -> None:
        if self._handle is not None:
            return
        if is_remote_path(self.profile_dir):
            raise PortalProfileError("O perfil do navegador deve ficar em disco local.")
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        marker = self.profile_dir / PROFILE_MARKER
        legacy_marker = self.profile_dir / LEGACY_PROFILE_MARKER
        foreign_entries = {
            entry.name
            for entry in self.profile_dir.iterdir()
            if entry.name not in {PROFILE_MARKER, LEGACY_PROFILE_MARKER, PROFILE_LOCK}
        }
        if foreign_entries and not marker.is_file() and not legacy_marker.is_file():
            raise PortalProfileError(
                "Escolha uma pasta vazia e dedicada; o perfil pessoal não pode ser usado."
            )
        if not marker.exists():
            marker.write_text("Perfil exclusivo do Fiscal Downloader.\n", encoding="utf-8")

        lock_path = self.profile_dir / PROFILE_LOCK
        handle = lock_path.open("a+b")
        if lock_path.stat().st_size == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            self._lock(handle)
        except OSError as exc:
            handle.close()
            raise PortalProfileInUseError("O navegador já está aberto nesta máquina.") from exc
        self._handle = handle

    def release(self) -> None:
        if self._handle is None:
            return
        try:
            self._handle.seek(0)
            self._unlock(self._handle)
        finally:
            self._handle.close()
            self._handle = None

    def clear(self) -> None:
        """Delete only a closed profile bearing the application marker."""
        if self._handle is not None:
            raise PortalProfileError("Feche o portal antes de limpar a sessão.")
        marker = self.profile_dir / PROFILE_MARKER
        legacy_marker = self.profile_dir / LEGACY_PROFILE_MARKER
        if not self.profile_dir.exists():
            return
        if is_remote_path(self.profile_dir) or not (marker.is_file() or legacy_marker.is_file()):
            raise PortalProfileError("A pasta não foi reconhecida como perfil do aplicativo.")
        try:
            shutil.rmtree(self.profile_dir)
        except OSError as exc:
            raise PortalProfileError("Não foi possível limpar a sessão local.") from exc

    @staticmethod
    def _lock(handle: BinaryIO) -> None:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    @staticmethod
    def _unlock(handle: BinaryIO) -> None:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

"""User-selected destination validation, including reachable network paths."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class DestinationValidation:
    valid: bool
    path: Path
    message: str


def is_supported_destination(value: str | Path) -> bool:
    """Accept local, mapped and UNC syntax; reachability is checked separately."""
    raw = str(value).strip()
    if not raw or "\x00" in raw:
        return False
    return True


def validate_writable_destination(
    value: str | Path,
    *,
    create: bool = True,
) -> DestinationValidation:
    path = Path(value).expanduser()
    if not is_supported_destination(path):
        return DestinationValidation(False, path, "Escolha uma pasta de destino válida.")
    try:
        if create:
            path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            return DestinationValidation(False, path, "A pasta de destino não existe.")
        descriptor, test_path = tempfile.mkstemp(prefix=".fiscal-write-test-", dir=path)
        os.close(descriptor)
        Path(test_path).unlink()
    except OSError:
        return DestinationValidation(False, path, "A pasta não permite gravação.")
    return DestinationValidation(True, path.resolve(), "Pasta pronta para uso.")

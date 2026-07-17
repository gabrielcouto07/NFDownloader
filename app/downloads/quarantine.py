"""Move an invalid local file aside without overwriting prior evidence."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from shutil import move


def quarantine_file(source: Path, quarantine_root: Path) -> Path:
    if not source.is_file():
        raise FileNotFoundError(source)
    quarantine_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    destination = quarantine_root / f"{source.stem}_{stamp}{source.suffix}"
    move(str(source), str(destination))
    return destination

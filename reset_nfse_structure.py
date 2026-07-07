"""Recreate the NFSE folder tree in the configured storage root."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
from shutil import move

from app.config import settings
from app.services.storage_service import StorageService


def _build_required_paths(base_dir: Path) -> list[Path]:
    return [
        base_dir / "logs",
        base_dir / ".exports",
        base_dir / ".quarantine",
        base_dir / "NFSE" / "EMITIDAS" / "XML",
        base_dir / "NFSE" / "EMITIDAS" / "PDF",
        base_dir / "NFSE" / "RECEBIDAS" / "XML",
        base_dir / "NFSE" / "RECEBIDAS" / "PDF",
    ]


def _resolve_base_dir(storage_root: str | None) -> Path:
    if storage_root:
        return settings.resolve_path(storage_root)
    return settings.get_storage_base_path()


def _next_backup_path(base_dir: Path) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    candidate = base_dir / f"NFSE_OLD_BACKUP_{timestamp}"
    suffix = 1
    while candidate.exists():
        candidate = base_dir / f"NFSE_OLD_BACKUP_{timestamp}_{suffix}"
        suffix += 1
    return candidate


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Backup the current NFSE folder and recreate the clean operational structure."
    )
    parser.add_argument(
        "--storage-root",
        help="Optional override for the app storage root. Defaults to XML_STORAGE_DIR from .env.",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually move the current NFSE folder and recreate the clean structure.",
    )
    args = parser.parse_args()

    base_dir = _resolve_base_dir(args.storage_root)
    nfse_dir = base_dir / "NFSE"
    backup_dir = _next_backup_path(base_dir)
    required_paths = _build_required_paths(base_dir)

    print(f"Configured storage root: {base_dir}")
    print(f"NFSE target folder: {nfse_dir}")
    if nfse_dir.exists():
        print(f"Existing NFSE folder will be moved to: {backup_dir}")
    else:
        print("No existing NFSE folder found. A fresh one will be created.")

    print("Folders that will exist after reset:")
    for path in required_paths:
        print(f" - {path}")

    if not args.execute:
        print("")
        print("Preview only. Re-run with --execute to apply the reset.")
        return 0

    base_dir.mkdir(parents=True, exist_ok=True)

    if nfse_dir.exists():
        move(str(nfse_dir), str(backup_dir))
        print(f"Backup created: {backup_dir}")

    report = StorageService(base_dir).ensure_nfse_clean_structure()
    for path in report["created"]:
        print(f"Created: {path}")
    for path in report["verified"]:
        print(f"Verified: {path}")

    print("Clean NFSE structure created successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

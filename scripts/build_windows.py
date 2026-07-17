"""Reproducible one-directory Windows build for Fiscal Downloader."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "FiscalDownloader.spec"
EXECUTABLE = ROOT / "dist" / "FiscalDownloader" / "FiscalDownloader.exe"


def main() -> int:
    if sys.platform != "win32":
        print("O build oficial deve ser executado no Windows.")
        return 2
    for directory in (ROOT / "build", ROOT / "dist"):
        if directory.exists():
            shutil.rmtree(directory)
    command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", str(SPEC)]
    completed = subprocess.run(command, cwd=ROOT, check=False)
    if completed.returncode != 0:
        return completed.returncode
    if not EXECUTABLE.is_file():
        print(f"Executável não encontrado em {EXECUTABLE}")
        return 1
    print(f"Build concluído: {EXECUTABLE}")
    print(f"Tamanho do executável: {EXECUTABLE.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Desktop entry point."""

from __future__ import annotations

import sys

from app.desktop.application import run_application


def main() -> int:
    return run_application(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())

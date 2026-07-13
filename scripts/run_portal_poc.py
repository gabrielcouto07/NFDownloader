"""Run only the visible-browser and manual-login portal POC."""

from __future__ import annotations

import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import settings  # noqa: E402
from app.portal_automation import (  # noqa: E402
    BrowserManager,
    PortalBrowserConfig,
    PortalStateDetector,
    SessionManager,
)
from app.portal_automation.exceptions import PortalAutomationError  # noqa: E402


def run() -> int:
    """Open the portal, wait for the operator, and stop before any query."""
    if not settings.portal_automation_enabled:
        print(
            "POC desativada. Defina PORTAL_AUTOMATION_ENABLED=true somente para esta validacao."
        )
        return 2

    manager: BrowserManager | None = None
    try:
        config = PortalBrowserConfig.from_app_settings(settings)
        manager = BrowserManager(config)
        detector = PortalStateDetector(config.allowed_hosts)
        session = SessionManager(manager, detector)

        print("POC controlada: navegador persistente e autenticacao manual.")
        print("Esta execucao nao consulta, filtra ou baixa notas fiscais.")
        session.open_for_manual_login()
        snapshot = session.wait_for_operator_confirmation()
        print(
            "Autenticacao registrada por confirmacao manual do operador "
            f"no dominio permitido ({snapshot.host})."
        )
        print(
            "POC concluida neste ponto. A autenticacao ainda nao e detectada por seletor do portal."
        )

        if config.keep_browser_open:
            input("Pressione ENTER para encerrar o navegador da POC: ")
        return 0
    except KeyboardInterrupt:
        print("POC interrompida pelo operador.")
        return 130
    except PortalAutomationError as exc:
        print(f"POC nao concluida: {exc}")
        return 1
    finally:
        if manager is not None:
            manager.close(force=True)


if __name__ == "__main__":
    raise SystemExit(run())

"""Run the accompanied browser/login POC, optionally with Inspector."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import settings  # noqa: E402
from app.domain.enums import PortalStatus  # noqa: E402
from app.portal import (  # noqa: E402
    BrowserManager,
    MANUAL_LOGIN_MESSAGE,
    PortalBrowserConfig,
    PortalStateDetector,
    SessionManager,
)
from app.portal.diagnostics import (  # noqa: E402
    write_inspection_checklist,
    write_safe_runtime_inventory,
)
from app.portal.exceptions import PortalError  # noqa: E402


def print_state(snapshot) -> None:
    print(f"Estado detectado: {snapshot.status.value}")
    print(f"URL sanitizada: {snapshot.safe_path or 'indisponível'}")
    if snapshot.markers:
        print("Marcadores estruturais: " + ", ".join(snapshot.markers))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="POC acompanhada do navegador do portal.")
    parser.add_argument(
        "--inspect",
        action="store_true",
        help="Abrir o Playwright Inspector sem capturar conteúdo da página.",
    )
    return parser.parse_args(argv)


def run(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    browser: BrowserManager | None = None
    try:
        config = PortalBrowserConfig.from_app_settings(settings)
        config.validate()
        browser = BrowserManager(config)
        session = SessionManager(browser, PortalStateDetector(config.allowed_hosts))
        session.open_for_manual_login()
        print(MANUAL_LOGIN_MESSAGE)

        if args.inspect:
            print(
                "Use o Inspector apenas para observar atributos estáveis. "
                "Não copie dados fiscais, cookies ou conteúdo de sessão."
            )
            print(
                "Execução pausada pelo Playwright Inspector. "
                "Clique em Resume para continuar."
            )
            browser.open_inspector()
            snapshot = session.current_state()
            print_state(snapshot)
            checklist = write_inspection_checklist(
                settings.get_portal_diagnostics_dir()
            )
            print(f"Checklist sem dados de página criado em: {checklist}")
            if browser.page is not None:
                inventory = write_safe_runtime_inventory(
                    browser.page,
                    settings.get_portal_diagnostics_dir(),
                    observed_hosts=browser.observed_hosts,
                )
                print(f"Inventário estrutural sanitizado criado em: {inventory}")
        else:
            snapshot = session.wait_for_authentication(
                timeout_seconds=config.auth_timeout_seconds,
                poll_interval_seconds=config.auth_poll_interval_ms / 1_000,
                on_state_change=print_state,
            )
        print(f"Estado final observado: {snapshot.status.value}")
        print("Domínios observados (sem caminhos ou parâmetros):")
        for host in browser.observed_hosts:
            print(f"- {host}")
        if snapshot.status != PortalStatus.AUTHENTICATED_DASHBOARD:
            print("O Dashboard autenticado ainda não foi comprovado pelos marcadores validados.")
        print("A POC termina sem consultar ou baixar notas.")
        return 0
    except KeyboardInterrupt:
        print("POC cancelada pelo operador.")
        return 130
    except PortalError as exc:
        print(f"POC não concluída: {exc}")
        return 1
    finally:
        if browser is not None:
            browser.close()


if __name__ == "__main__":
    raise SystemExit(run())

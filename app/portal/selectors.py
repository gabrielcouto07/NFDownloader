"""Registry for selectors observed during accompanied validation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class PortalSelector:
    name: str
    page: str
    purpose: str
    primary_strategy: str | None = None
    safe_fallback: str | None = None
    last_validated_on: date | None = None
    required: bool = True

    @property
    def confirmed(self) -> bool:
        return bool(self.primary_strategy and self.last_validated_on)


RECEIVED_NOTES_PATH = "/EmissorNacional/Notas/Recebidas"
ISSUED_NOTES_PATH = "/EmissorNacional/Notas/Emitidas"


# Confirmed on the real Notas Recebidas page during accompanied inspection on
# 2026-07-13. The table has one <table>, six cells per row, and a pager.
QUERY_SELECTORS = (
    PortalSelector(
        name="received_notes_menu",
        page="dashboard",
        purpose="Abrir o menu de NFS-e Recebidas",
        primary_strategy='get_by_role("link", name="NFS-e Recebidas", exact=True)',
        safe_fallback='get_by_text("NFS-e Recebidas", exact=True)',
        last_validated_on=date(2026, 7, 13),
    ),
    PortalSelector(
        name="issued_notes_menu",
        page="dashboard",
        purpose="Abrir o menu de NFS-e Emitidas",
        primary_strategy='get_by_role("link", name="NFS-e Emitidas", exact=True)',
        safe_fallback='get_by_text("NFS-e Emitidas", exact=True)',
        last_validated_on=date(2026, 7, 13),
        required=False,
    ),
    PortalSelector(
        name="date_from",
        page="notes",
        purpose="Campo Data Inicial",
        primary_strategy='locator("#datainicio")',
        safe_fallback='locator("[name=datainicio]")',
        last_validated_on=date(2026, 7, 13),
    ),
    PortalSelector(
        name="date_to",
        page="notes",
        purpose="Campo Data Final",
        primary_strategy='locator("#datafim")',
        safe_fallback='locator("[name=datafim]")',
        last_validated_on=date(2026, 7, 13),
    ),
    PortalSelector(
        name="filter_button",
        page="notes",
        purpose="Aplicar o período",
        primary_strategy='get_by_role("button", name="Filtrar", exact=True)',
        safe_fallback='locator("button[type=submit]").filter(has_text="Filtrar")',
        last_validated_on=date(2026, 7, 13),
    ),
    PortalSelector(
        name="results_table",
        page="notes",
        purpose="Tabela real de NFS-e",
        primary_strategy='locator("table").first',
        safe_fallback='get_by_role("table").first',
        last_validated_on=date(2026, 7, 13),
    ),
    PortalSelector(
        name="result_rows",
        page="notes",
        purpose="Linhas tbody tr da tabela",
        primary_strategy='locator("table").first.locator("tbody tr")',
        safe_fallback=None,
        last_validated_on=date(2026, 7, 13),
    ),
    PortalSelector(
        name="xml_availability",
        page="notes",
        purpose="Indicação de XML disponível na linha",
        primary_strategy='get_by_text("Download XML", exact=True)',
        safe_fallback=None,
        last_validated_on=date(2026, 7, 13),
        required=False,
    ),
    PortalSelector(
        name="pagination",
        page="notes",
        purpose="Controles da paginação da tabela",
        primary_strategy='locator(".pagination").first',
        safe_fallback='locator("[class*=pagination]").first',
        last_validated_on=date(2026, 7, 13),
        required=False,
    ),
)


# Confirmed visually on the authenticated Dashboard during the accompanied
# test on 2026-07-13. These labels are structural and contain no taxpayer data.
AUTHENTICATED_DASHBOARD_TEXTS = {
    "portal_contribuinte_heading": "PORTAL CONTRIBUINTE",
    "my_data_navigation": "Meus dados",
    "drafts_navigation": "Rascunhos",
    "recent_issued_notes_heading": "Últimas NFS-e emitidas nos últimos 30 dias",
}


AUTHENTICATED_DASHBOARD_MARKERS = (
    PortalSelector(
        name="portal_contribuinte_heading",
        page="dashboard",
        purpose="Confirmar a área autenticada do contribuinte",
        primary_strategy=(
            f'get_by_text("{AUTHENTICATED_DASHBOARD_TEXTS["portal_contribuinte_heading"]}", '
            "exact=True)"
        ),
        safe_fallback=None,
        last_validated_on=date(2026, 7, 13),
    ),
    PortalSelector(
        name="my_data_navigation",
        page="dashboard",
        purpose="Confirmar a navegação interna autenticada",
        primary_strategy=(
            f'get_by_text("{AUTHENTICATED_DASHBOARD_TEXTS["my_data_navigation"]}", exact=True)'
        ),
        safe_fallback=None,
        last_validated_on=date(2026, 7, 13),
    ),
    PortalSelector(
        name="drafts_navigation",
        page="dashboard",
        purpose="Confirmar uma opção interna autenticada",
        primary_strategy=(
            f'get_by_text("{AUTHENTICATED_DASHBOARD_TEXTS["drafts_navigation"]}", exact=True)'
        ),
        safe_fallback=None,
        last_validated_on=date(2026, 7, 13),
        required=False,
    ),
    PortalSelector(
        name="recent_issued_notes_heading",
        page="dashboard",
        purpose="Confirmar um painel exclusivo do Dashboard",
        primary_strategy=(
            f'get_by_text("{AUTHENTICATED_DASHBOARD_TEXTS["recent_issued_notes_heading"]}", '
            "exact=True)"
        ),
        safe_fallback=None,
        last_validated_on=date(2026, 7, 13),
        required=False,
    ),
)


INSPECTION_TARGETS = tuple(
    PortalSelector(name=name, page=page, purpose=purpose, required=required)
    for name, page, purpose, required in (
        ("received_notes", "navigation", "Navegar para notas recebidas", True),
        ("issued_notes", "navigation", "Navegar para notas emitidas", False),
        ("date_from", "received_notes", "Campo de data inicial", True),
        ("date_to", "received_notes", "Campo de data final", True),
        ("filter_button", "received_notes", "Aplicar os filtros do portal", True),
        ("results_table", "received_notes", "Tabela de resultados", True),
        ("result_row", "received_notes", "Linha de uma nota", True),
        ("next_page", "received_notes", "Avançar a paginação", False),
        ("download_menu", "received_notes", "Menu de ações da nota", True),
        ("xml_action", "received_notes", "Ação normal de XML", True),
        ("pdf_action", "received_notes", "Ação normal de PDF", True),
        ("loading", "received_notes", "Estado de carregamento", False),
        ("empty_results", "received_notes", "Resultado vazio", True),
        ("session_expired", "global", "Sessão expirada", True),
        ("human_verification", "global", "Verificação que exige ação humana", True),
        ("portal_error", "global", "Erro geral do portal", True),
    )
)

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

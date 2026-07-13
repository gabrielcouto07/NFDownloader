"""Registry for selectors observed during accompanied validation.

No definitive selector is recorded yet. Entries describe inspection targets only.
"""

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


INSPECTION_TARGETS = tuple(
    PortalSelector(name=name, page=page, purpose=purpose, required=required)
    for name, page, purpose, required in (
        ("authenticated_page", "authenticated", "Identificar a tela após o login manual", True),
        ("internal_navigation", "authenticated", "Confirmar a navegação interna", True),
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

"""Registry for selectors observed during accompanied validation.

No definitive selector is recorded yet. Entries describe inspection targets only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class PortalSelector:
    name: str
    purpose: str
    primary_strategy: str | None = None
    safe_fallback: str | None = None
    last_validated_on: date | None = None

    @property
    def confirmed(self) -> bool:
        return bool(self.primary_strategy and self.last_validated_on)


INSPECTION_TARGETS = tuple(
    PortalSelector(name=name, purpose=purpose)
    for name, purpose in (
        ("authenticated_page", "Identificar a tela após o login manual"),
        ("received_notes", "Navegar para notas recebidas"),
        ("issued_notes", "Navegar para notas emitidas"),
        ("date_from", "Campo de data inicial"),
        ("date_to", "Campo de data final"),
        ("filter_button", "Aplicar os filtros do portal"),
        ("results_table", "Tabela de resultados"),
        ("result_row", "Linha de uma nota"),
        ("next_page", "Avançar a paginação"),
        ("download_menu", "Menu de ações da nota"),
        ("xml_action", "Ação normal de XML"),
        ("pdf_action", "Ação normal de PDF"),
        ("loading", "Estado de carregamento"),
        ("empty_results", "Resultado vazio"),
        ("session_expired", "Sessão expirada"),
        ("human_verification", "Verificação que exige ação humana"),
    )
)

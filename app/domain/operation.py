"""Local operation inputs independent from any portal selector."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from app.domain.enums import DownloadFormat, NoteDirection
from app.domain.note import PortalNote


MAX_PERIOD_DAYS = 30


@dataclass(frozen=True)
class QueryFilters:
    direction: NoteDirection
    date_from: date
    date_to: date
    file_format: DownloadFormat
    include_cancelled: bool = True
    search_text: str | None = None

    def validate(self) -> None:
        if not isinstance(self.direction, NoteDirection):
            raise ValueError("O tipo de nota informado não é válido.")
        if not isinstance(self.file_format, DownloadFormat):
            raise ValueError("O formato de arquivo informado não é válido.")
        if self.date_from > self.date_to:
            raise ValueError("A data inicial não pode ser posterior à data final.")
        if (self.date_to - self.date_from).days + 1 > MAX_PERIOD_DAYS:
            raise ValueError("O período máximo permitido pelo portal é de 30 dias.")


@dataclass(frozen=True)
class DestinationOptions:
    root: Path
    create_format_folders: bool = True
    create_period_folder: bool = True
    separate_directions: bool = True


@dataclass(frozen=True)
class DownloadSelection:
    """Notes chosen in the dashboard together with their original query."""

    filters: QueryFilters
    notes: tuple[PortalNote, ...]
    destination: DestinationOptions

    def validate(self) -> None:
        self.filters.validate()
        if not self.notes:
            raise ValueError("Selecione ao menos uma nota para baixar.")
        if any(not isinstance(note, PortalNote) for note in self.notes):
            raise ValueError("A seleção contém uma nota inválida.")
        if not str(self.destination.root).strip():
            raise ValueError("Escolha uma pasta de destino.")

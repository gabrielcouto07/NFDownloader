"""Local operation inputs independent from any portal selector."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from app.domain.enums import DownloadFormat, NoteDirection


MAX_PERIOD_DAYS = 30


@dataclass(frozen=True)
class QueryFilters:
    direction: NoteDirection
    date_from: date
    date_to: date
    file_format: DownloadFormat
    include_cancelled: bool = True

    def validate(self) -> None:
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

"""Export options and itemized results."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from app.domain.enums import FileStatus


@dataclass(frozen=True)
class ExportOptions:
    root: Path
    date_from: date
    date_to: date
    separate_directions: bool = True
    create_period_folder: bool = True
    separate_status: bool = True
    separate_formats: bool = True


@dataclass(frozen=True)
class ExportFileResult:
    document_id: int
    format: str
    status: FileStatus
    path: Path | None
    sha256: str | None
    message: str | None = None


@dataclass(frozen=True)
class ExportSummary:
    results: tuple[ExportFileResult, ...]

    @property
    def saved(self) -> int:
        return sum(result.status == FileStatus.DOWNLOADED for result in self.results)

    @property
    def existing(self) -> int:
        return sum(result.status == FileStatus.ALREADY_EXISTS for result in self.results)

    @property
    def unavailable(self) -> int:
        return sum(result.status == FileStatus.UNAVAILABLE for result in self.results)

    @property
    def failed(self) -> int:
        return sum(result.status in {FileStatus.FAILED, FileStatus.INVALID} for result in self.results)

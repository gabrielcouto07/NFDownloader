"""Desktop business models."""

from app.domain.enums import DownloadFormat, FileStatus, NoteDirection, PortalStatus
from app.domain.note import PortalNote
from app.domain.operation import DestinationOptions, QueryFilters

__all__ = [
    "DestinationOptions",
    "DownloadFormat",
    "FileStatus",
    "NoteDirection",
    "PortalNote",
    "PortalStatus",
    "QueryFilters",
]

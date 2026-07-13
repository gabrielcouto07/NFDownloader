"""Business enums shown by the desktop interface."""

from enum import Enum


class PortalStatus(str, Enum):
    CLOSED = "Fechado"
    WAITING_LOGIN = "Aguardando login"
    AUTHENTICATED = "Autenticado"
    SESSION_EXPIRED = "Sessão expirada"
    ERROR = "Erro"


class NoteDirection(str, Enum):
    RECEIVED = "recebidas"
    ISSUED = "emitidas"


class DownloadFormat(str, Enum):
    XML = "xml"
    PDF = "pdf"
    BOTH = "xml_pdf"


class FileStatus(str, Enum):
    PENDING = "pending"
    DOWNLOADED = "downloaded"
    ALREADY_EXISTS = "already_exists"
    UNAVAILABLE = "unavailable"
    INVALID = "invalid"
    FAILED = "failed"
    CANCELLED = "cancelled"

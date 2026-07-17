"""Business enums shown by the desktop interface."""

from enum import Enum


class PortalStatus(str, Enum):
    CLOSED = "Fechado"
    OPEN = "Aberto"
    WAITING_LOGIN = "Aguardando login"
    AUTHENTICATION_IN_PROGRESS = "Autenticação em andamento"
    CAPTCHA_REQUIRED = "Verificação necessária"
    AUTHENTICATED_DASHBOARD = "Autenticado"
    RECEIVED_NOTES_PAGE = "Notas Recebidas"
    ISSUED_NOTES_PAGE = "Notas Emitidas"
    SESSION_EXPIRED = "Sessão expirada"
    PORTAL_ERROR = "Erro do portal"
    LAYOUT_CHANGED = "Portal alterado"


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

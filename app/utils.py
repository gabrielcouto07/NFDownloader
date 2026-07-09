"""
General application utilities.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import getpass
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
import socket
from typing import Any
import unicodedata
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import settings


LOGGING_STATE: dict[str, Any] = {
    "log_file": None,
    "log_writable": False,
    "console_only": True,
}


def _resolve_log_file(active_settings=settings) -> Path:
    if hasattr(active_settings, "get_log_file_path"):
        return active_settings.get_log_file_path()

    configured = (active_settings.log_file or "").strip()
    if configured:
        return active_settings.resolve_path(configured)
    return active_settings.get_storage_logs_dir() / "nfedownloader.log"


def get_startup_log_path(active_settings=settings) -> Path:
    """Return the startup log path inside the shared logs directory."""
    return active_settings.get_storage_logs_dir() / "startup.log"


def setup_logging(active_settings=settings) -> logging.Logger:
    """Configure console + file logging without duplicate handlers."""
    app_logger = logging.getLogger("nfe_downloader")
    level = getattr(logging, str(active_settings.log_level).upper(), logging.INFO)
    app_logger.setLevel(level)
    app_logger.propagate = False

    for handler in list(app_logger.handlers):
        app_logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    formatter = logging.Formatter("[%(asctime)s] %(levelname)s - %(name)s - %(message)s")

    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    if hasattr(console_handler.stream, "reconfigure"):
        console_handler.stream.reconfigure(encoding="utf-8", errors="replace")
    console_handler.setFormatter(formatter)
    app_logger.addHandler(console_handler)

    log_file_path = _resolve_log_file(active_settings)
    log_writable = False

    try:
        log_file_path.parent.mkdir(parents=True, exist_ok=True)
        log_file_path.touch(exist_ok=True)
        file_handler = RotatingFileHandler(
            log_file_path,
            maxBytes=2 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)
        app_logger.addHandler(file_handler)
        log_writable = True
    except Exception as exc:
        app_logger.warning(
            "Nao foi possivel inicializar log em arquivo %s. O console continuara ativo. Motivo: %s",
            log_file_path,
            exc,
        )

    LOGGING_STATE.update(
        {
            "log_file": str(log_file_path),
            "log_writable": log_writable,
            "console_only": not log_writable,
        }
    )

    return app_logger


def get_logging_status() -> dict[str, Any]:
    """Return the current logging destination status."""
    return dict(LOGGING_STATE)


def write_startup_log(message: str, active_settings=settings) -> None:
    """Append a startup line to the dedicated startup log file."""
    startup_log = get_startup_log_path(active_settings)
    startup_log.parent.mkdir(parents=True, exist_ok=True)
    line = f"[{datetime.now().isoformat(timespec='seconds')}] {message}\n"
    with startup_log.open("a", encoding="utf-8") as handle:
        handle.write(line)


logger = setup_logging(settings)


def get_app_timezone(active_settings=settings) -> ZoneInfo:
    """Return the configured application timezone."""
    timezone_name = getattr(active_settings, "timezone", "America/Sao_Paulo")
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=-3), name=timezone_name)


def now_local(active_settings=settings) -> datetime:
    """Return the current timezone-aware datetime for the application."""
    return datetime.now(tz=get_app_timezone(active_settings))


def ensure_local_timezone(value: datetime | None, active_settings=settings) -> datetime | None:
    """Normalize datetimes to the configured application timezone."""
    if value is None:
        return None

    app_timezone = get_app_timezone(active_settings)
    if value.tzinfo is None:
        return value.replace(tzinfo=app_timezone)
    return value.astimezone(app_timezone)


def to_db_datetime(value: datetime | None, active_settings=settings) -> datetime | None:
    """Store datetimes as local naive values while keeping app logic timezone-aware."""
    localized = ensure_local_timezone(value, active_settings)
    return localized.replace(tzinfo=None) if localized else None


def db_now(active_settings=settings) -> datetime:
    """Return the current local time in the format stored by SQLite."""
    return to_db_datetime(now_local(active_settings), active_settings)


def format_datetime_br(
    value: datetime | None,
    *,
    include_seconds: bool = False,
    active_settings=settings,
) -> str:
    """Format a datetime using the Brazilian presentation standard."""
    localized = ensure_local_timezone(value, active_settings)
    if not localized:
        return "Nunca"

    pattern = "%d/%m/%Y %H:%M:%S" if include_seconds else "%d/%m/%Y %H:%M"
    return localized.strftime(pattern)


def format_block_until(value: datetime | None, active_settings=settings) -> str:
    """Format a block timestamp as HH:MM de DD/MM/AAAA."""
    localized = ensure_local_timezone(value, active_settings)
    if not localized:
        return "horario indisponivel"
    return localized.strftime("%H:%M de %d/%m/%Y")


def parse_date_input(value: str | date | None) -> date | None:
    """Accept ISO or Brazilian date strings and convert them to date objects."""
    if value is None or isinstance(value, date):
        return value

    candidate = str(value).strip()
    if not candidate:
        return None

    for pattern in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(candidate, pattern).date()
        except ValueError:
            continue

    raise ValueError("Data invalida. Use DD/MM/AAAA.")


def sanitize_filename(filename: str) -> str:
    """Remove invalid characters from a filename."""
    normalized = unicodedata.normalize("NFKD", filename)
    filename = normalized.encode("ascii", "ignore").decode("ascii")
    invalid_chars = '<>:"/\\|?*'
    for char in invalid_chars:
        filename = filename.replace(char, "_")
    filename = filename.replace(" ", "_")
    return filename[:200]


def _ascii_text(value: str | None) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    return normalized.encode("ascii", "ignore").decode("ascii")


def _sanitize_tomador_name(tomador: str | None) -> str:
    candidate = _ascii_text(tomador).upper()
    candidate = re.sub(r"[^A-Z0-9 ]+", " ", candidate)
    candidate = re.sub(r"\s+", " ", candidate).strip()
    if not candidate:
        return "SEM_TOMADOR"
    return candidate.replace(" ", "_")[:30]


def _sanitize_nfse_number(numero: str | None) -> str:
    candidate = _ascii_text(numero).upper()
    candidate = re.sub(r"[^A-Z0-9]+", "", candidate)
    if not candidate:
        return "SEM_NUMERO"
    if len(candidate) > 30:
        return candidate[:15]
    return candidate


def build_file_name(tipo: str, data_emissao: str, numero: str, tomador: str) -> str:
    """Build the human-readable final NFS-e XML/PDF filename."""
    normalized_tipo = str(tipo or "").strip().upper()
    if normalized_tipo not in {"XML", "PDF"}:
        normalized_tipo = "XML"

    date_text = str(data_emissao or "").strip()
    try:
        date_text = parse_date_input(date_text).isoformat() if date_text else "SEM_DATA"
    except ValueError:
        date_text = _ascii_text(date_text)[:10] or "SEM_DATA"

    number_text = _sanitize_nfse_number(numero)
    tomador_text = _sanitize_tomador_name(tomador)
    extension = normalized_tipo.lower()
    return sanitize_filename(f"NFSE-{normalized_tipo}-{date_text}-{number_text}-{tomador_text}.{extension}")


def file_already_exists_on_disk(folder: Path, nfse_key: str) -> bool:
    """Return True when a target folder already contains a file whose name includes the NFS-e key."""
    key = sanitize_filename(str(nfse_key or "").strip())
    if not key or not folder.exists() or not folder.is_dir():
        return False

    normalized_key = key.upper()
    try:
        return any(normalized_key in candidate.name.upper() for candidate in folder.iterdir() if candidate.is_file())
    except OSError as exc:
        logger.warning("Nao foi possivel verificar arquivos existentes em disco. pasta=%s erro=%s", folder, exc)
        return False


def get_runtime_identity() -> str:
    """Return hostname and OS user in the operational log format."""
    return f"{socket.gethostname()}\\{getpass.getuser()}"


def format_cnpj(cnpj: str) -> str:
    """Format CNPJ using the standard mask."""
    if len(cnpj) != 14 or not cnpj.isdigit():
        return cnpj
    return f"{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}"


def clean_cnpj(cnpj: str) -> str:
    """Normalize a CNPJ-like identifier while preserving alphanumeric characters."""
    return "".join(char for char in str(cnpj or "") if char.isalnum()).upper()

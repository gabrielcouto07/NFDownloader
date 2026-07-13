"""
Central application configuration.
"""

import os
from pathlib import Path
from datetime import date

from pydantic import AliasChoices, Field, PrivateAttr
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)


PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Application settings loaded from .env."""

    _effective_storage_dir: Path | None = PrivateAttr(default=None)
    _effective_log_file: Path | None = PrivateAttr(default=None)

    app_name: str = "Fiscal Downloader"
    app_host: str = "127.0.0.1"
    app_port: int = 8001
    debug: bool = False

    sqlite_db_path: str = "./data/nfe_downloader.db"

    sefaz_env: str = "homologacao"
    company_cnpj: str = ""
    uf_code: str = "31"

    cert_file: str = ""
    cert_password: str = ""

    xml_storage_dir: str = r"J:\TI\teste\FiscalDownloader"

    use_mock_sefaz: bool = True
    nfse_api_base_url: str = ""
    nfse_distribution_api_base_url: str = ""
    nfse_danfse_api_base_url: str = ""
    nfse_api_token: str = ""
    nfse_api_timeout_seconds: int = 30
    nfse_pdf_official_url_template: str = ""
    nfse_danfse_api_deprecated: bool = False
    nfse_search_mode: str = "cursor"
    nfse_smart_search_max_calls: int = 15
    nfse_real_max_batches: int = 1
    nfse_real_max_batches_per_cycle: int = 1
    nfse_manual_search_min_batches: int = 1
    nfse_historical_recovery_enabled: bool = True
    nfse_historical_recovery_max_batches: int = 150
    nfse_historical_recovery_start_nsu: str = "0"
    nfse_real_max_docs_per_run: int = 500
    nfse_max_empty_filter_batches: int = 3
    nfse_real_stop_after_batches_past_period: int = 5
    nfse_real_batch_pause_ms: int = 0
    nfse_real_start_nsu: str = ""
    nfse_base_nsu: str = "350000000000000"
    nfse_lock_timeout_minutes: int = 30
    nfse_validation_mode: bool = False
    nfse_stop_after_first_match: bool = False
    nfse_background_sync_enabled: bool = False
    nfse_sync_interval_seconds: int = 75
    nfse_stop_when_reach_target_period: bool = True
    nfse_save_all_received_dfes: bool = False
    nfse_rate_limit_default_seconds: int = Field(
        default=900,
        validation_alias=AliasChoices("NFSE_RATE_LIMIT_DEFAULT_SECONDS", "NFSE_RATE_LIMIT_FALLBACK_SECONDS"),
    )
    nfse_rate_limit_max_auto_retry_seconds: int = 5
    nfse_transient_retry_attempts: int = 2
    nfse_transient_retry_base_seconds: int = 2
    nfse_enable_pdf_fallback: bool = Field(
        default=False,
        validation_alias=AliasChoices("NFSE_ENABLE_PDF_FALLBACK", "NFSE_GENERATE_PDF_FALLBACK"),
    )
    nfse_collision_policy: str = "skip"

    log_level: str = "INFO"
    log_file: str = r"J:\TI\teste\FiscalDownloader\logs\nfedownloader.log"
    timezone: str = "America/Sao_Paulo"
    max_files_per_operation: int = 50
    sefaz_warning_threshold: int = 15
    sefaz_hard_block_threshold: int = 19
    sefaz_window_minutes: int = 60
    real_max_period_days: int = 31
    real_nsu_retry_cooldown_minutes: int = 5
    allow_admin_nsu_reset: bool = False

    # POC do Portal Nacional da NFS-e. Desativada e sem URL presumida por padrao.
    portal_automation_enabled: bool = False
    portal_base_url: str = ""
    portal_allowed_hosts: str = "nfse.gov.br"
    portal_browser: str = "chromium"
    portal_headless: bool = False
    portal_user_data_dir: str = "./data/browser_profile"
    portal_download_temp_dir: str = "./data/downloads_temp"
    portal_action_delay_ms: int = 300
    portal_download_timeout_seconds: int = 120
    portal_page_timeout_seconds: int = 60
    portal_max_download_retries: int = 2
    portal_max_notes_per_operation: int = 500
    portal_max_period_days: int = 30
    portal_require_manual_login: bool = True
    portal_keep_browser_open: bool = True

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Prefer project .env over machine-wide variables."""
        if os.getenv("NFE_DOWNLOADER_TESTING", "").lower() == "1":
            return init_settings, env_settings, dotenv_settings, file_secret_settings
        return init_settings, dotenv_settings, env_settings, file_secret_settings

    def resolve_path(self, value: str) -> Path:
        """Resolve relative paths from project root."""
        if not value:
            return PROJECT_ROOT

        path = Path(value).expanduser()
        if path.is_absolute():
            return path

        return (PROJECT_ROOT / path).resolve()

    def mode_label(self) -> str:
        """Return a short label for UI and logs."""
        return "MOCK" if self.use_mock_sefaz else f"SEFAZ {self.sefaz_env.upper()}"

    def sefaz_env_label(self) -> str:
        """Return the active SEFAZ environment label for the UI."""
        return f"SEFAZ {self.sefaz_env.upper()}"

    def runtime_mode(self) -> str:
        """Return a simple machine-friendly runtime mode."""
        return "MOCK" if self.use_mock_sefaz else "REAL"

    def get_nfse_real_start_nsu_override(self) -> int | None:
        """Return the explicit NSU override when configured for a real test."""
        candidate = str(self.nfse_real_start_nsu or "").strip()
        if not candidate:
            return None
        return max(0, int(candidate))

    def get_nfse_base_nsu(self) -> int:
        """Return the configured base NSU used when smart lookup is unavailable."""
        candidate = str(self.nfse_base_nsu or "").strip()
        if not candidate:
            return 0
        return max(0, int(candidate))

    def get_nfse_historical_recovery_start_nsu(self) -> int:
        """Return the NSU used for controlled historical period recovery."""
        candidate = str(self.nfse_historical_recovery_start_nsu or "").strip()
        if not candidate:
            return 0
        return max(0, int(candidate))

    def get_sefaz_tp_amb(self) -> str:
        """Return SEFAZ environment code."""
        return "1" if self.sefaz_env == "producao" else "2"

    def get_nfse_distribution_base_url(self, environment: str | None = None) -> str:
        """Return the configured ADN distribution endpoint base URL."""
        env = environment or self.sefaz_env
        configured = (self.nfse_distribution_api_base_url or self.nfse_api_base_url or "").strip().rstrip("/")
        if configured:
            return configured
        if env == "producao":
            return "https://adn.nfse.gov.br/contribuintes"
        return "https://adn.producaorestrita.nfse.gov.br/contribuintes"

    def get_nfse_danfse_base_url(self, environment: str | None = None) -> str:
        """Return the configured DANFSe endpoint base URL."""
        env = environment or self.sefaz_env
        configured = (self.nfse_danfse_api_base_url or "").strip().rstrip("/")
        if configured:
            return configured
        if env == "producao":
            return "https://adn.nfse.gov.br/danfse"
        return "https://adn.producaorestrita.nfse.gov.br/danfse"

    def is_nfse_danfse_api_deprecated(self, *, reference_date: date | None = None) -> bool:
        """Return whether the legacy DANFSe API should be skipped."""
        if bool(self.nfse_danfse_api_deprecated):
            return True
        if os.getenv("NFE_DOWNLOADER_TESTING", "").lower() == "1":
            return False
        today = reference_date or date.today()
        return today >= date(2026, 7, 15)

    def validate_required_fields(self) -> dict[str, str]:
        """Validate only fields that matter for the current mode."""
        errors: dict[str, str] = {}

        if self.company_cnpj:
            normalized_company_cnpj = "".join(char for char in self.company_cnpj if char.isalnum()).upper()
            if len(normalized_company_cnpj) < 14:
                errors["company_cnpj"] = "CNPJ deve conter ao menos 14 caracteres alfanumericos apos remover a mascara"
        elif not self.use_mock_sefaz:
            errors["company_cnpj"] = "CNPJ da empresa e obrigatorio no modo real"

        if self.sefaz_env not in ("producao", "homologacao"):
            errors["sefaz_env"] = "SEFAZ_ENV deve ser 'producao' ou 'homologacao'"

        if self.uf_code:
            if len(self.uf_code) != 2 or not self.uf_code.isdigit():
                errors["uf_code"] = "UF_CODE deve conter 2 digitos numericos do codigo IBGE"
        elif not self.use_mock_sefaz:
            errors["uf_code"] = "UF_CODE e obrigatorio no modo real"

        if not self.use_mock_sefaz:
            if not self.cert_file:
                errors["cert_file"] = "Caminho do certificado nao foi informado"
            elif not self.resolve_path(self.cert_file).exists():
                errors["cert_file"] = (
                    f"Arquivo de certificado nao encontrado: {self.resolve_path(self.cert_file)}"
                )

            if not self.cert_password:
                errors["cert_password"] = "Senha do certificado nao foi informada"

        return errors

    def ensure_directories(self) -> None:
        """Create only the base directories needed for startup."""
        self.resolve_path(self.sqlite_db_path).parent.mkdir(parents=True, exist_ok=True)

        storage_dir = self._ensure_storage_directory()
        self.get_storage_logs_dir().mkdir(parents=True, exist_ok=True)
        self.get_storage_exports_dir().mkdir(parents=True, exist_ok=True)
        self.get_storage_quarantine_dir().mkdir(parents=True, exist_ok=True)
        self.get_storage_runtime_dir().mkdir(parents=True, exist_ok=True)
        self.get_runtime_certificates_dir().mkdir(parents=True, exist_ok=True)
        self.get_nfse_root_path().mkdir(parents=True, exist_ok=True)
        self.get_nfse_runtime_dir().mkdir(parents=True, exist_ok=True)
        self.get_nfse_state_dir().mkdir(parents=True, exist_ok=True)
        self.get_nfse_lock_dir().mkdir(parents=True, exist_ok=True)
        self.get_nfse_cache_dir().mkdir(parents=True, exist_ok=True)

        log_file_path = self._resolve_log_file_path(storage_dir)
        log_file_path.parent.mkdir(parents=True, exist_ok=True)
        self._effective_log_file = log_file_path

    def get_database_url(self) -> str:
        """Return SQLAlchemy SQLite URL."""
        return f"sqlite:///{self.resolve_path(self.sqlite_db_path)}"

    def get_storage_base_path(self) -> Path:
        """Return the storage root directory."""
        return self._effective_storage_dir or self.resolve_path(self.xml_storage_dir)

    def get_nfse_root_path(self) -> Path:
        """Return the dedicated NFS-e root used by the operational downloader."""
        return self.get_storage_base_path() / "NFSE"

    def get_storage_logs_dir(self) -> Path:
        """Return the shared human-readable logs folder."""
        return self.get_storage_base_path() / "logs"

    def get_storage_exports_dir(self) -> Path:
        """Return the shared export folder used by the NFSE downloader."""
        return self.get_storage_base_path() / ".exports"

    def get_storage_quarantine_dir(self) -> Path:
        """Return the shared quarantine folder used by the NFSE downloader."""
        return self.get_storage_base_path() / ".quarantine"

    def get_storage_runtime_dir(self) -> Path:
        """Return the shared runtime support directory under the storage root."""
        return self.get_storage_base_path() / ".runtime"

    def get_runtime_certificates_dir(self) -> Path:
        """Return the shared runtime directory for prepared mTLS certificate files."""
        return self.get_storage_runtime_dir() / "certificates"

    def get_nfse_runtime_dir(self) -> Path:
        """Return the local technical runtime area kept outside the shared NFSE tree."""
        return (PROJECT_ROOT / "data" / "nfse_runtime").resolve()

    def get_portal_user_data_dir(self) -> Path:
        """Return the dedicated local profile used only by portal automation."""
        return self.resolve_path(self.portal_user_data_dir)

    def get_portal_download_temp_dir(self) -> Path:
        """Return the local staging directory reserved for browser downloads."""
        return self.resolve_path(self.portal_download_temp_dir)

    def get_nfse_state_dir(self) -> Path:
        """Return the shared state folder outside the final NFSE tree."""
        return self.get_nfse_runtime_dir() / "state"

    def get_nfse_lock_dir(self) -> Path:
        """Return the shared lock folder outside the final NFSE tree."""
        return self.get_nfse_runtime_dir() / "locks"

    def get_nfse_lock_file_path(self) -> Path:
        """Return the shared network lock file path."""
        return self.get_nfse_lock_dir() / "nfse_download.lock"

    def get_nfse_cache_dir(self) -> Path:
        """Return the shared technical cache folder outside the final NFSE tree."""
        return self.get_nfse_runtime_dir() / "cache"

    def get_nfse_quarantine_dir(self) -> Path:
        """Return the local technical quarantine folder for invalid temp artifacts."""
        return self.get_nfse_runtime_dir() / "quarantine"

    def get_log_file_path(self) -> Path:
        """Return the effective log file path used by the runtime bootstrap."""
        return self._effective_log_file or self._resolve_log_file_path(self.get_storage_base_path())

    def _ensure_storage_directory(self) -> Path:
        preferred = self.resolve_path(self.xml_storage_dir)
        try:
            preferred.mkdir(parents=True, exist_ok=True)
            self._effective_storage_dir = preferred
            return preferred
        except OSError:
            fallback = (PROJECT_ROOT / "data" / "fallback_storage").resolve()
            fallback.mkdir(parents=True, exist_ok=True)
            self._effective_storage_dir = fallback
            return fallback

    def _resolve_log_file_path(self, storage_dir: Path) -> Path:
        configured = (self.log_file or "").strip()
        if configured:
            candidate = Path(configured).expanduser()
            if candidate.is_absolute():
                try:
                    candidate.parent.mkdir(parents=True, exist_ok=True)
                    return candidate
                except OSError:
                    pass

        return storage_dir / "logs" / "nfedownloader.log"


settings = Settings()
settings.ensure_directories()

from pathlib import Path

from app.config import OFFICIAL_PORTAL_LOGIN_URL, Settings


EXPECTED_ADN_KEYS = {
    "ADN_ENVIRONMENT",
    "ADN_TIMEOUT_SECONDS",
    "ADN_RATE_LIMIT_DEFAULT_SECONDS",
    "ADN_MAX_BATCHES_PER_UPDATE",
    "DESKTOP_UPDATE_ON_OPEN",
}


def test_safe_portal_defaults_are_complete(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        portal_user_data_dir=str(tmp_path / "profile"),
        portal_download_temp_dir=str(tmp_path / "downloads"),
        portal_diagnostics_dir=str(tmp_path / "diagnostics"),
        desktop_database_path=str(tmp_path / "desktop.db"),
    )

    assert settings.portal_automation_enabled is True
    assert settings.portal_base_url == OFFICIAL_PORTAL_LOGIN_URL
    assert settings.portal_browser == "chromium"
    assert settings.portal_headless is False
    assert settings.portal_require_manual_login is True
    assert settings.portal_page_timeout_seconds == 60
    assert settings.portal_auth_timeout_seconds == 300
    assert settings.portal_auth_poll_interval_ms == 750
    assert settings.portal_download_timeout_seconds == 120
    assert settings.portal_max_download_retries == 2
    assert settings.portal_max_period_days == 30


def test_env_example_has_unique_supported_keys_and_no_legacy_secret() -> None:
    env_path = Path(__file__).resolve().parents[1] / ".env.example"
    lines = env_path.read_text(encoding="utf-8").splitlines()
    keys = [
        line.split("=", 1)[0].strip()
        for line in lines
        if line.strip() and not line.lstrip().startswith("#") and "=" in line
    ]
    source = "\n".join(lines).upper()

    assert EXPECTED_ADN_KEYS.issubset(keys)
    assert len(keys) == len(set(keys))
    assert not any(key.startswith("PORTAL_") for key in keys)
    assert "CERT_FILE" not in source
    assert "CERT_PASSWORD" not in source
    assert "COMPANY_CNPJ" not in source

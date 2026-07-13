from pathlib import Path

from app.config import OFFICIAL_PORTAL_LOGIN_URL, Settings


EXPECTED_PORTAL_KEYS = {
    "PORTAL_AUTOMATION_ENABLED",
    "PORTAL_BASE_URL",
    "PORTAL_ALLOWED_HOSTS",
    "PORTAL_BROWSER",
    "PORTAL_HEADLESS",
    "PORTAL_REQUIRE_MANUAL_LOGIN",
    "PORTAL_USER_DATA_DIR",
    "PORTAL_DOWNLOAD_TEMP_DIR",
    "PORTAL_DIAGNOSTICS_DIR",
    "PORTAL_PAGE_TIMEOUT_SECONDS",
    "PORTAL_AUTH_TIMEOUT_SECONDS",
    "PORTAL_AUTH_POLL_INTERVAL_MS",
    "PORTAL_RESULTS_STABLE_READS",
    "PORTAL_RESULTS_POLL_INTERVAL_MS",
    "PORTAL_MAX_PAGES",
    "PORTAL_MAX_NOTES",
    "PORTAL_DOWNLOAD_TIMEOUT_SECONDS",
    "PORTAL_ACTION_DELAY_MS",
    "PORTAL_MAX_DOWNLOAD_RETRIES",
    "PORTAL_MAX_PERIOD_DAYS",
    "PORTAL_KEEP_BROWSER_OPEN",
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

    assert EXPECTED_PORTAL_KEYS.issubset(keys)
    assert len(keys) == len(set(keys))
    assert "PORTAL_ALLOWED_DOMAINS" not in keys
    assert "CERT_FILE" not in source
    assert "CERT_PASSWORD" not in source
    assert "NFSE_API" not in source
    assert "NEXT_NSU" not in source

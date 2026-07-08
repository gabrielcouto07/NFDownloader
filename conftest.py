"""
Shared pytest fixtures.
"""

from __future__ import annotations

import asyncio
import inspect
import os
from pathlib import Path
import shutil
import tempfile


TEST_RUNTIME_ROOT = Path(tempfile.mkdtemp(prefix="nfe_downloader_tests_"))
TEST_STORAGE_ROOT = TEST_RUNTIME_ROOT / "storage"
TEST_LOG_FILE = TEST_RUNTIME_ROOT / "logs" / "nfedownloader.log"
TEST_DB_FILE = TEST_RUNTIME_ROOT / "data" / "test.db"

os.environ["USE_MOCK_SEFAZ"] = "true"
os.environ["SEFAZ_ENV"] = "homologacao"
os.environ["APP_HOST"] = "127.0.0.1"
os.environ["APP_PORT"] = "8001"
os.environ["DEBUG"] = "false"
os.environ["COMPANY_CNPJ"] = "12345678000195"
os.environ["UF_CODE"] = "31"
os.environ["LOG_LEVEL"] = "INFO"
os.environ["NFE_DOWNLOADER_TESTING"] = "1"
os.environ["SQLITE_DB_PATH"] = str(TEST_DB_FILE)
os.environ["XML_STORAGE_DIR"] = str(TEST_STORAGE_ROOT)
os.environ["LOG_FILE"] = str(TEST_LOG_FILE)

import pytest

from app.config import settings
from app.database import SessionLocal, init_db
from app.models import AppState, Document, NfseCursorState, SyncLog
from app.services.storage_service import storage_manager
from app.utils import setup_logging


@pytest.fixture(scope="session", autouse=True)
def test_runtime_root():
    """Provide a deterministic temporary runtime root for the whole suite."""
    yield TEST_RUNTIME_ROOT
    shutil.rmtree(TEST_RUNTIME_ROOT, ignore_errors=True)


@pytest.fixture(autouse=True)
def isolated_runtime():
    """Keep database, storage and logging isolated from the local machine .env."""
    settings.use_mock_sefaz = True
    settings.sefaz_env = "homologacao"
    settings.app_host = "127.0.0.1"
    settings.app_port = 8001
    settings.log_level = "INFO"
    settings.sqlite_db_path = str(TEST_DB_FILE)
    settings.xml_storage_dir = str(TEST_STORAGE_ROOT)
    settings.log_file = str(TEST_LOG_FILE)
    settings.allow_admin_nsu_reset = False
    settings.real_nsu_retry_cooldown_minutes = 5
    settings.nfse_real_start_nsu = ""
    settings.nfse_base_nsu = "350000000000000"
    settings.nfse_danfse_api_deprecated = False

    shutil.rmtree(TEST_STORAGE_ROOT, ignore_errors=True)
    shutil.rmtree(settings.get_nfse_runtime_dir(), ignore_errors=True)
    settings.ensure_directories()

    storage_manager.base_dir = settings.get_storage_base_path()
    storage_manager.root_path = settings.get_nfse_root_path()
    storage_manager.logs_dir = settings.get_storage_logs_dir()
    storage_manager.exports_dir = settings.get_storage_exports_dir()
    storage_manager.network_quarantine_dir = settings.get_storage_quarantine_dir()
    storage_manager.runtime_dir = settings.get_nfse_runtime_dir()
    storage_manager.cache_dir = settings.get_nfse_cache_dir()
    storage_manager.quarantine_dir = settings.get_nfse_quarantine_dir()
    storage_manager.ensure_base_structure()
    setup_logging(settings)
    TEST_LOG_FILE.write_text("", encoding="utf-8")
    init_db()

    session = SessionLocal()
    session.query(Document).delete()
    session.query(AppState).delete()
    session.query(NfseCursorState).delete()
    session.query(SyncLog).delete()
    session.commit()
    session.close()

    try:
        yield TEST_RUNTIME_ROOT
    finally:
        cleanup_session = SessionLocal()
        cleanup_session.query(Document).delete()
        cleanup_session.query(AppState).delete()
        cleanup_session.query(NfseCursorState).delete()
        cleanup_session.query(SyncLog).delete()
        cleanup_session.commit()
        cleanup_session.close()


def pytest_pyfunc_call(pyfuncitem):
    """Run async tests without requiring an external pytest asyncio plugin."""
    test_function = pyfuncitem.obj
    if not asyncio.iscoroutinefunction(test_function):
        return None

    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        expected_args = {
            name: pyfuncitem.funcargs[name]
            for name in inspect.signature(test_function).parameters
            if name in pyfuncitem.funcargs
        }
        loop.run_until_complete(test_function(**expected_args))
    finally:
        asyncio.set_event_loop(None)
        loop.close()
    return True

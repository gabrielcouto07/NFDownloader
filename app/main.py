"""
Bootstrap principal da aplicacao FastAPI.
"""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.cert_handler import CertificateHandler
from app.clients.nfse_client import NfseClient
from app.config import settings
from app.database import init_db
from app.routers import documents, storage, sync, ui
from app.services.sync_worker import sync_worker
from app.utils import get_logging_status, setup_logging


logger = setup_logging(settings)


def _static_directory() -> Path:
    """Retorna o diretorio de arquivos estaticos."""
    return Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Inicializa recursos essenciais no startup e faz logs de encerramento."""
    setup_logging(settings)
    logger.info("Inicializando bootstrap da aplicacao")
    init_db()
    logger.info("Banco de dados inicializado")

    config_errors = settings.validate_required_fields()
    if config_errors:
        logger.warning("Aplicacao iniciada com pendencias de configuracao:")
        for field, message in config_errors.items():
            logger.warning(" - %s: %s", field, message)
        if not settings.use_mock_sefaz:
            logger.warning("Modo real pode falhar ate as pendencias acima serem corrigidas.")
    else:
        logger.info("Configuracao validada para subida local")

    if settings.sefaz_env == "producao":
        logger.warning("[ATENCAO] Sistema iniciado em ambiente de PRODUCAO.")

    startup_client = NfseClient()
    logger.info(
        "Iniciando em modo %s, CNPJ %s, endpoint_nfs_e=%s",
        settings.sefaz_env.upper(),
        settings.company_cnpj or "nao informado",
        startup_client.api_base_url,
    )

    cert_status = CertificateHandler(settings).health_payload()
    logger.info(
        "Ambiente ativo=%s endpoint=%s tpAmb=%s cert_cnpj=%s",
        settings.sefaz_env.upper(),
        startup_client.api_base_url,
        settings.get_sefaz_tp_amb(),
        cert_status.get("cert_subject_cnpj") or "nao identificado",
    )
    logger.info(
        "cert_status=%s cert_expires=%s",
        cert_status.get("cert_status"),
        cert_status.get("cert_expires"),
    )

    logger.info(
        "Servidor preparado em http://%s:%s [%s]",
        settings.app_host,
        settings.app_port,
        settings.mode_label(),
    )
    logger.info("Log em arquivo: %s", get_logging_status().get("log_file"))

    yield

    await sync_worker.shutdown()
    logger.info("Aplicacao encerrada")


def create_app() -> FastAPI:
    """Cria a instancia da aplicacao com bootstrap minimo e previsivel."""
    application = FastAPI(
        title=settings.app_name,
        debug=settings.debug,
        version="0.1.0",
        lifespan=lifespan,
    )
    application.state.logging = get_logging_status()

    static_path = _static_directory()
    if static_path.exists():
        application.mount("/static", StaticFiles(directory=str(static_path)), name="static")
    else:
        logger.warning("Diretorio de arquivos estaticos nao encontrado: %s", static_path)

    application.include_router(ui.router, tags=["UI"])
    application.include_router(sync.router, prefix="/sync", tags=["Sincronizacao"])
    application.include_router(sync.router, prefix="/api/sync", tags=["Sincronizacao"])
    application.include_router(documents.router, prefix="/documents", tags=["Documentos"])
    application.include_router(storage.router, prefix="/api/storage", tags=["Storage"])

    @application.get("/health", tags=["Health"])
    async def health_check():
        """Endpoint simples para smoke check local."""
        cert_status = CertificateHandler(settings).health_payload()
        nfse_client = NfseClient()
        return {
            "status": "ok",
            "app": settings.app_name,
            "debug": settings.debug,
            "mode": settings.runtime_mode(),
            "host": settings.app_host,
            "port": settings.app_port,
            "sefaz_env": settings.sefaz_env,
            "sefaz_endpoint": nfse_client.api_base_url,
            "sefaz_tp_amb": settings.get_sefaz_tp_amb(),
            "storage_path": str(settings.get_storage_base_path()),
            "logging": get_logging_status(),
            "safety": {
                "max_files_per_operation": settings.max_files_per_operation,
                "sefaz_warning_threshold": settings.sefaz_warning_threshold,
                "sefaz_hard_block_threshold": settings.sefaz_hard_block_threshold,
                "sefaz_window_minutes": settings.sefaz_window_minutes,
            },
            **cert_status,
        }

    return application


app = create_app()


def run() -> None:
    """Sobe o servidor local de forma previsivel."""
    import uvicorn

    uvicorn.run(
        app,
        host=settings.app_host,
        port=settings.app_port,
        reload=False,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    run()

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
from app.services.storage_service import storage_manager
from app.services.sync_worker import sync_worker
from app.utils import get_logging_status, setup_logging, write_startup_log


logger = setup_logging(settings)


def _static_directory() -> Path:
    """Retorna o diretorio de arquivos estaticos."""
    return Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Inicializa recursos essenciais no startup e faz logs de encerramento."""
    setup_logging(settings)
    logger.info("[STARTUP] Inicializando bootstrap da aplicacao")
    write_startup_log("[STARTUP] Inicializando bootstrap da aplicacao", settings)
    logger.info("[STARTUP] Using storage root: %s", settings.get_storage_base_path())
    write_startup_log(f"[STARTUP] Using storage root: {settings.get_storage_base_path()}", settings)
    logger.info("[STARTUP] Verifying NFSE storage structure...")
    write_startup_log("[STARTUP] Verifying NFSE storage structure...", settings)

    storage_report = storage_manager.ensure_nfse_clean_structure()
    for path in storage_report["created"]:
        logger.info("[STARTUP] Created folder: %s", path)
        write_startup_log(f"[STARTUP] Created folder: {path}", settings)
    for path in storage_report["verified"]:
        logger.info("[STARTUP] Verified folder: %s", path)
        write_startup_log(f"[STARTUP] Verified folder: {path}", settings)
    if storage_report["missing_after_check"]:
        missing = ", ".join(storage_report["missing_after_check"])
        logger.error("[STARTUP] Storage bootstrap failed. Missing: %s", missing)
        write_startup_log(f"[STARTUP] Storage bootstrap failed. Missing: {missing}", settings)
        raise RuntimeError(f"NFSE storage structure is not ready: {missing}")
    logger.info("[STARTUP] Storage structure ready.")
    write_startup_log("[STARTUP] Storage structure ready.", settings)

    storage_audit = storage_manager.audit_nfse_structure()
    logger.info(
        "[STARTUP] Storage audit clean=%s unexpected=%s misplaced=%s",
        storage_audit["clean"],
        len(storage_audit["unexpected_folders"]),
        len(storage_audit["misplaced_files"]),
    )
    write_startup_log(
        "[STARTUP] Storage audit clean="
        f"{storage_audit['clean']} unexpected={len(storage_audit['unexpected_folders'])} "
        f"misplaced={len(storage_audit['misplaced_files'])}",
        settings,
    )

    init_db()
    logger.info("[STARTUP] Banco de dados inicializado")
    write_startup_log("[STARTUP] Banco de dados inicializado", settings)

    config_errors = settings.validate_required_fields()
    if config_errors:
        logger.warning("[STARTUP] Aplicacao iniciada com pendencias de configuracao:")
        for field, message in config_errors.items():
            logger.warning("[STARTUP] - %s: %s", field, message)
            write_startup_log(f"[STARTUP] - {field}: {message}", settings)
        if not settings.use_mock_sefaz:
            logger.warning("[STARTUP] Modo real pode falhar ate as pendencias acima serem corrigidas.")
    else:
        logger.info("[STARTUP] Configuracao validada para subida local")
        write_startup_log("[STARTUP] Configuracao validada para subida local", settings)

    if settings.sefaz_env == "producao":
        logger.warning("[STARTUP] [ATENCAO] Sistema iniciado em ambiente de PRODUCAO.")
        write_startup_log("[STARTUP] [ATENCAO] Sistema iniciado em ambiente de PRODUCAO.", settings)

    startup_client = NfseClient()
    logger.info(
        "[STARTUP] Iniciando em modo %s, CNPJ %s, endpoint_nfs_e=%s",
        settings.sefaz_env.upper(),
        settings.company_cnpj or "nao informado",
        startup_client.api_base_url,
    )
    write_startup_log(
        "[STARTUP] Iniciando em modo "
        f"{settings.sefaz_env.upper()}, CNPJ {settings.company_cnpj or 'nao informado'}, "
        f"endpoint_nfs_e={startup_client.api_base_url}",
        settings,
    )
    logger.warning(
        "[STARTUP] DANFSe legacy API scheduled for discontinuation on 2026-07-15. "
        "Normal downloads save only official PDF payloads unless local fallback is explicitly enabled."
    )
    write_startup_log(
        "[STARTUP] DANFSe legacy API scheduled for discontinuation on 2026-07-15. "
        "Normal downloads save only official PDF payloads unless local fallback is explicitly enabled.",
        settings,
    )

    certificate_handler = CertificateHandler(settings)
    runtime_cert_state = certificate_handler.prepare_runtime_certificate_files()
    cert_status = certificate_handler.health_payload()
    logger.info(
        "[STARTUP] Ambiente ativo=%s endpoint=%s tpAmb=%s cert_cnpj=%s",
        settings.sefaz_env.upper(),
        startup_client.api_base_url,
        settings.get_sefaz_tp_amb(),
        cert_status.get("cert_subject_cnpj") or "nao identificado",
    )
    write_startup_log(
        "[STARTUP] Ambiente ativo="
        f"{settings.sefaz_env.upper()} endpoint={startup_client.api_base_url} "
        f"tpAmb={settings.get_sefaz_tp_amb()} cert_cnpj={cert_status.get('cert_subject_cnpj') or 'nao identificado'}",
        settings,
    )
    logger.info(
        "[STARTUP] cert_status=%s cert_expires=%s",
        cert_status.get("cert_status"),
        cert_status.get("cert_expires"),
    )
    write_startup_log(
        f"[STARTUP] cert_status={cert_status.get('cert_status')} cert_expires={cert_status.get('cert_expires')}",
        settings,
    )
    logger.info(
        "[STARTUP] cert_runtime_dir=%s prepared=%s cert_exists=%s key_exists=%s",
        cert_status.get("cert_runtime_dir"),
        runtime_cert_state.get("prepared"),
        cert_status.get("cert_runtime_cert_exists"),
        cert_status.get("cert_runtime_key_exists"),
    )
    write_startup_log(
        "[STARTUP] cert_runtime_dir="
        f"{cert_status.get('cert_runtime_dir')} prepared={runtime_cert_state.get('prepared')} "
        f"cert_exists={cert_status.get('cert_runtime_cert_exists')} "
        f"key_exists={cert_status.get('cert_runtime_key_exists')}",
        settings,
    )

    logger.info(
        "[STARTUP] Servidor preparado em http://%s:%s [%s]",
        settings.app_host,
        settings.app_port,
        settings.mode_label(),
    )
    write_startup_log(
        f"[STARTUP] Servidor preparado em http://{settings.app_host}:{settings.app_port} [{settings.mode_label()}]",
        settings,
    )
    logger.info("[STARTUP] Log em arquivo: %s", get_logging_status().get("log_file"))
    write_startup_log(f"[STARTUP] Log em arquivo: {get_logging_status().get('log_file')}", settings)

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
        storage_audit = storage_manager.audit_nfse_structure()
        return {
            "status": "ok",
            "app": settings.app_name,
            "debug": settings.debug,
            "mode": settings.runtime_mode(),
            "host": settings.app_host,
            "port": settings.app_port,
            "sefaz_env": settings.sefaz_env,
            "sefaz_endpoint": nfse_client.api_base_url,
            "danfse_endpoint": nfse_client.danfse_base_url,
            "danfse_api_deprecated": settings.is_nfse_danfse_api_deprecated(),
            "danfse_hard_dependency": False,
            "pdf_generation_mode": (
                "official_only"
                if not settings.nfse_enable_pdf_fallback
                else "official_with_local_fallback"
            ),
            "sefaz_tp_amb": settings.get_sefaz_tp_amb(),
            "storage_path": str(settings.get_storage_base_path()),
            "storage": storage_manager.get_storage_info(),
            "storage_audit": {
                "clean": storage_audit["clean"],
                "unexpected_folders": len(storage_audit["unexpected_folders"]),
                "misplaced_files": len(storage_audit["misplaced_files"]),
            },
            "logging": get_logging_status(),
            "certificate_runtime": {
                "runtime_dir": cert_status.get("cert_runtime_dir"),
                "prepared": cert_status.get("cert_runtime_prepared"),
                "cert_path": cert_status.get("cert_runtime_cert_path"),
                "key_path": cert_status.get("cert_runtime_key_path"),
                "chain_path": cert_status.get("cert_runtime_chain_path"),
                "cert_exists": cert_status.get("cert_runtime_cert_exists"),
                "key_exists": cert_status.get("cert_runtime_key_exists"),
                "chain_exists": cert_status.get("cert_runtime_chain_exists"),
                "cert_readable": cert_status.get("cert_runtime_cert_readable"),
                "key_readable": cert_status.get("cert_runtime_key_readable"),
                "chain_readable": cert_status.get("cert_runtime_chain_readable"),
                "metadata_exists": cert_status.get("cert_runtime_metadata_exists"),
            },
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

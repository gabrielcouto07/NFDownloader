"""UI-independent end-to-end catalog update, local query and export workflow."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from app.adn.client import AdnDistributionClient
from app.adn.config import AdnClientConfig, AdnEnvironment
from app.catalog.coverage_service import CoverageService
from app.catalog.cursor_repository import CursorRepository
from app.catalog.document_repository import DocumentRepository
from app.catalog.inbox_repository import InboxRepository
from app.catalog.models import (
    CatalogCoverage,
    CatalogDocument,
    CoverageAssessment,
    SyncSummary,
)
from app.catalog.processor import BatchProcessor
from app.catalog.sync_service import CatalogSyncService
from app.certificate.models import CertificateInfo
from app.certificate.service import CertificateStoreService
from app.certificate.windows_store import WindowsCertificateHttpTransport
from app.config import Settings
from app.exports.models import ExportOptions, ExportSummary
from app.exports.service import ExportService
from app.nfse.models import DocumentDirection
from app.nfse.parser import NfseXmlParser
from app.nfse.pdf_provider import OfficialPdfProvider, OfficialPdfStatus
from app.persistence.database import LocalDatabase


@dataclass(frozen=True)
class CatalogQueryRequest:
    direction: DocumentDirection
    date_from: date
    date_to: date
    formats: tuple[str, ...]
    include_cancelled: bool
    destination: Path
    separate_status: bool = True
    create_period_folder: bool = True
    separate_formats: bool = True

    def validate(self) -> None:
        if self.date_from > self.date_to:
            raise ValueError("A data inicial não pode ser posterior à data final.")
        if not self.formats or any(value not in {"xml", "pdf"} for value in self.formats):
            raise ValueError("Escolha XML, PDF ou ambos.")
        if not str(self.destination).strip():
            raise ValueError("Escolha uma pasta de destino.")


@dataclass(frozen=True)
class WorkflowSummary:
    sync: SyncSummary
    coverage: CoverageAssessment
    documents: tuple[CatalogDocument, ...]
    export: ExportSummary
    pdf_available: int
    pdf_unavailable: int
    cancelled: bool
    report_path: Path


@dataclass(frozen=True)
class UpdateSummary:
    sync: SyncSummary
    coverage: CatalogCoverage | None
    cancelled: bool


class DesktopWorkflowService:
    def __init__(
        self,
        settings: Settings,
        certificates: CertificateStoreService,
        database: LocalDatabase,
    ):
        self.settings = settings
        self.certificates = certificates
        self.database = database
        self.database.initialize()

    def list_certificates(self) -> tuple[CertificateInfo, ...]:
        return self.certificates.list_certificates()

    def verify_certificate(self, thumbprint: str):
        return self.certificates.validate(thumbprint)

    def get_catalog_coverage(self, thumbprint: str) -> CatalogCoverage | None:
        certificate, environment, components = self._components(thumbprint)
        _, _, coverage, _, _ = components
        return coverage.get(certificate.cnpj or "", environment.value)

    def update_catalog(
        self,
        thumbprint: str,
        *,
        cancelled: Callable[[], bool] = lambda: False,
        progress: Callable[[str, int, int], None] | None = None,
    ) -> UpdateSummary:
        certificate, environment, components = self._components(thumbprint)
        sync_service, _, coverage, _, _ = components
        summary = sync_service.sync(
            certificate.cnpj or "",
            environment.value,
            max_batches=self.settings.adn_max_batches_per_update,
            cancelled=cancelled,
            on_progress=progress,
        )
        return UpdateSummary(
            summary,
            coverage.get(certificate.cnpj or "", environment.value),
            summary.cancelled,
        )

    def execute(
        self,
        thumbprint: str,
        request: CatalogQueryRequest,
        *,
        cancelled: Callable[[], bool] = lambda: False,
        progress: Callable[[str, int, int], None] | None = None,
    ) -> WorkflowSummary:
        request.validate()
        certificate, environment, components = self._components(thumbprint)
        _, documents_repository, coverage_service, pdf_provider, exporter = components
        company_cnpj = certificate.cnpj or ""
        # Date filters are deliberately local. Network distribution is only
        # performed by the explicit "Atualizar catálogo" operation.
        sync = SyncSummary(0, 0, 0, 0, 0, False, False)
        if progress:
            progress("Consultando catálogo local", 0, 0)
        assessment = coverage_service.assess(
            company_cnpj,
            environment.value,
            request.date_from,
            request.date_to,
        )
        found = documents_repository.query_by_period(
            company_cnpj=company_cnpj,
            environment=environment.value,
            direction=request.direction,
            date_from=request.date_from,
            date_to=request.date_to,
            include_cancelled=request.include_cancelled,
        )
        pdf_available = pdf_unavailable = 0
        if "pdf" in request.formats:
            refreshed: list[CatalogDocument] = []
            total = len(found)
            for index, document in enumerate(found, start=1):
                if cancelled():
                    refreshed.append(document)
                    continue
                if progress:
                    progress("Obtendo PDFs oficiais", index, total)
                result = pdf_provider.get(document)
                if result.status in {
                    OfficialPdfStatus.AVAILABLE,
                    OfficialPdfStatus.ALREADY_CACHED,
                }:
                    pdf_available += 1
                else:
                    pdf_unavailable += 1
                refreshed.append(documents_repository.get(document.id) or document)
            found = tuple(refreshed)
        if progress:
            progress("Exportando arquivos", 0, len(found))
        export = exporter.export(
            found,
            formats=request.formats,
            options=ExportOptions(
                root=request.destination,
                date_from=request.date_from,
                date_to=request.date_to,
                separate_status=request.separate_status,
                create_period_folder=request.create_period_folder,
                separate_formats=request.separate_formats,
            ),
        )
        report_path = self._write_report(
            environment=environment.value,
            request=request,
            sync=sync,
            assessment=assessment,
            documents=found,
            export=export,
            pdf_available=pdf_available,
            pdf_unavailable=pdf_unavailable,
        )
        return WorkflowSummary(
            sync,
            assessment,
            found,
            export,
            pdf_available,
            pdf_unavailable,
            sync.cancelled or cancelled(),
            report_path,
        )

    def _components(self, thumbprint: str):
        validation = self.certificates.validate(thumbprint)
        if not validation.valid:
            raise ValueError(validation.message)
        certificate = validation.certificate
        if not certificate.cnpj:
            raise ValueError("Não foi possível identificar o CNPJ do certificado.")
        environment = AdnEnvironment(self.settings.adn_environment.strip().lower())
        config = AdnClientConfig.for_environment(
            environment,
            timeout_seconds=self.settings.adn_timeout_seconds,
            rate_limit_default_seconds=self.settings.adn_rate_limit_default_seconds,
        )
        transport = WindowsCertificateHttpTransport(certificate.thumbprint)
        client = AdnDistributionClient(config, transport)
        catalog_root = self.settings.get_catalog_root()
        cursors = CursorRepository(self.database)
        inbox = InboxRepository(self.database, catalog_root)
        documents = DocumentRepository(self.database)
        coverage = CoverageService(self.database)
        processor = BatchProcessor(
            documents,
            inbox,
            NfseXmlParser(),
            catalog_root,
        )
        sync = CatalogSyncService(
            client=client,
            cursors=cursors,
            inbox=inbox,
            processor=processor,
            coverage=coverage,
        )
        pdf = OfficialPdfProvider(config, transport, documents, catalog_root)
        exporter = ExportService(self.database)
        return certificate, environment, (sync, documents, coverage, pdf, exporter)

    def _write_report(
        self,
        *,
        environment: str,
        request: CatalogQueryRequest,
        sync: SyncSummary,
        assessment: CoverageAssessment,
        documents: tuple[CatalogDocument, ...],
        export: ExportSummary,
        pdf_available: int,
        pdf_unavailable: int,
    ) -> Path:
        directory = self.settings.get_catalog_root().parent / "reports"
        directory.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = directory / f"fiscal_downloader_{timestamp}.json"
        payload = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "environment": environment,
            "direction": request.direction.value,
            "date_from": request.date_from.isoformat(),
            "date_to": request.date_to.isoformat(),
            "coverage": assessment.status.value,
            "coverage_message": assessment.message,
            "batches": sync.batches,
            "documents_read": sync.documents_read,
            "documents_cataloged": sync.documents_cataloged,
            "notes_in_period": len(documents),
            "files_saved": export.saved,
            "files_existing": export.existing,
            "files_unavailable": export.unavailable,
            "files_failed": export.failed,
            "pdf_available": pdf_available,
            "pdf_unavailable": pdf_unavailable,
            "cancelled": sync.cancelled,
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

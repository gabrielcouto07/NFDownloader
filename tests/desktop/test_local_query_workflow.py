from datetime import date, datetime, timedelta, timezone

from app.catalog.coverage_service import CoverageService
from app.catalog.document_repository import DocumentRepository
from app.certificate.models import CertificateInfo
from app.config import Settings
from app.desktop.workflow import CatalogQueryRequest, DesktopWorkflowService
from app.exports.service import ExportService
from app.nfse.models import DocumentDirection
from app.persistence.database import LocalDatabase


class ForbiddenSync:
    def sync(self, *args, **kwargs):
        raise AssertionError("A consulta local não pode chamar a distribuição.")


class ForbiddenPdf:
    def get(self, document):
        raise AssertionError("Não há documentos no teste para consultar PDF.")


def certificate() -> CertificateInfo:
    now = datetime.now(timezone.utc)
    return CertificateInfo(
        thumbprint="A" * 40,
        friendly_name="Empresa Teste",
        cnpj="00902087300013",
        issuer="AC Teste",
        valid_from=now - timedelta(days=1),
        valid_to=now + timedelta(days=30),
        has_private_key=True,
        enhanced_key_usages=("1.3.6.1.5.5.7.3.2",),
        trusted=True,
    )


def test_execute_filters_and_exports_without_distribution_call(tmp_path) -> None:
    settings = Settings(
        desktop_database_path=str(tmp_path / "catalog.db"),
        catalog_root=str(tmp_path / "catalog"),
    )
    database = LocalDatabase(settings.get_desktop_database_path())
    service = DesktopWorkflowService(settings, certificates=object(), database=database)
    documents = DocumentRepository(database)
    coverage = CoverageService(database)
    service._components = lambda thumbprint: (
        certificate(),
        type("Environment", (), {"value": "homologacao"})(),
        (ForbiddenSync(), documents, coverage, ForbiddenPdf(), ExportService(database)),
    )
    destination = tmp_path / "exports"
    destination.mkdir()

    result = service.execute(
        "A" * 40,
        CatalogQueryRequest(
            direction=DocumentDirection.RECEIVED,
            date_from=date(2026, 7, 1),
            date_to=date(2026, 7, 31),
            formats=("xml",),
            include_cancelled=True,
            destination=destination,
        ),
    )

    assert result.sync.batches == 0
    assert result.documents == ()
    assert result.export.saved == 0

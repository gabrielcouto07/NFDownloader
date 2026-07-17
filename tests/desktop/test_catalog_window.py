from datetime import datetime, timedelta, timezone
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from app.certificate.models import CertificateInfo, CertificateValidation
from app.catalog.models import CatalogCoverage
from app.desktop.catalog_window import CatalogMainWindow
from app.persistence.database import LocalDatabase
from app.persistence.repositories import SettingsRepository


class Controller(QObject):
    certificates_loaded = Signal(object)
    certificate_verified = Signal(object)
    catalog_coverage_loaded = Signal(object)
    operation_started = Signal(str)
    progress_changed = Signal(str, int, int)
    operation_completed = Signal(object)
    operation_failed = Signal(str, str)

    def __init__(self, certificate):
        super().__init__()
        self.certificate = certificate
        self.executed = None
        self.updated = None
        self.cancelled = False

    def load_certificates(self):
        self.certificates_loaded.emit((self.certificate,))

    def verify_certificate(self, thumbprint):
        self.certificate_verified.emit(
            CertificateValidation(True, "Certificado pronto para uso.", self.certificate)
        )
        now = datetime.now(timezone.utc)
        self.catalog_coverage_loaded.emit(
            CatalogCoverage(
                company_cnpj=self.certificate.cnpj or "",
                environment="homologacao",
                first_contiguous_nsu=1,
                last_contiguous_nsu=10,
                earliest_document_date=now.date(),
                latest_document_date=now.date(),
                last_sync_at=now,
                initial_load_completed=True,
                continuous=True,
                warnings=(),
            )
        )

    def execute(self, thumbprint, request):
        self.executed = (thumbprint, request)

    def update_catalog(self, thumbprint):
        self.updated = thumbprint

    def cancel(self):
        self.cancelled = True

    def shutdown(self):
        return True


def cert() -> CertificateInfo:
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


def window(tmp_path: Path):
    database = LocalDatabase(tmp_path / "db.sqlite")
    database.initialize()
    controller = Controller(cert())
    result = CatalogMainWindow(
        controller,
        SettingsRepository(database),
        environment="homologacao",
    )
    return result, controller


def test_final_window_has_certificate_filters_destination_and_no_portal(qapp, tmp_path: Path) -> None:
    view, _ = window(tmp_path)
    qapp.processEvents()

    texts = " ".join(button.text() for button in view.findChildren(type(view.execute_button)))
    assert "Consultar e Baixar" in texts
    assert "Atualizar catálogo" in texts
    assert "Abrir Portal" not in texts
    assert view.certificate_panel.combo.count() == 1
    assert view.received_radio.isChecked()
    assert view.format_combo.count() == 3
    view.close()


def test_verification_enables_operation_and_builds_request(qapp, tmp_path: Path) -> None:
    view, controller = window(tmp_path)
    destination = tmp_path / "exports"
    destination.mkdir()
    view._last_destination = destination
    view.destination_label.setText(str(destination))

    view.certificate_panel.verify_button.click()
    qapp.processEvents()
    assert view.execute_button.isEnabled()
    assert "filtros usam somente o catálogo local" in view.coverage_label.text()
    view.execute_button.click()
    qapp.processEvents()

    assert controller.executed is not None
    thumbprint, request = controller.executed
    assert thumbprint == "A" * 40
    assert request.destination == destination
    assert request.formats == ("xml",)
    view.close()


def test_progress_and_cancel_keep_ui_responsive(qapp, tmp_path: Path) -> None:
    view, controller = window(tmp_path)
    view._certificate_verified = True
    controller.operation_started.emit("Atualizando catálogo")
    controller.progress_changed.emit("Processando lote", 1, 2)
    qapp.processEvents()

    assert view.cancel_button.isEnabled()
    assert view.progress.value() == 1
    view.cancel_button.click()
    assert controller.cancelled is True
    view.close()

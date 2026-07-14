"""Final desktop window: certificate, local catalog, period and export."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from PySide6.QtCore import QDate, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.catalog.models import CatalogCoverage, CatalogDocument, CoverageStatus
from app.certificate.models import CertificateInfo
from app.desktop.workflow import (
    CatalogQueryRequest,
    UpdateSummary,
    WorkflowSummary,
)
from app.downloads.destination import validate_writable_destination
from app.nfse.models import DocumentDirection
from app.persistence.repositories import SettingsRepository


class CertificatePanel(QGroupBox):
    def __init__(self) -> None:
        super().__init__("Certificado digital instalado no Windows")
        self.combo = QComboBox()
        self.refresh_button = QPushButton("Selecionar certificado")
        self.verify_button = QPushButton("Verificar")
        self.details = QLabel("Selecione e verifique um certificado para continuar.")
        self.details.setWordWrap(True)
        layout = QGridLayout(self)
        layout.addWidget(self.combo, 0, 0, 1, 3)
        layout.addWidget(self.refresh_button, 1, 0)
        layout.addWidget(self.verify_button, 1, 1)
        layout.addWidget(self.details, 2, 0, 1, 3)

    def set_certificates(self, certificates: tuple[CertificateInfo, ...]) -> None:
        previous = self.current_thumbprint()
        self.combo.clear()
        for certificate in certificates:
            label = (
                f"{certificate.friendly_name} — {certificate.masked_cnpj} — "
                f"válido até {certificate.valid_to.astimezone().strftime('%d/%m/%Y')}"
            )
            self.combo.addItem(label, certificate)
        if previous:
            for index in range(self.combo.count()):
                item = self.combo.itemData(index)
                if isinstance(item, CertificateInfo) and item.thumbprint == previous:
                    self.combo.setCurrentIndex(index)
                    break
        if not certificates:
            self.details.setText("Nenhum certificado empresarial foi encontrado em CurrentUser\\My.")

    def current(self) -> CertificateInfo | None:
        value = self.combo.currentData()
        return value if isinstance(value, CertificateInfo) else None

    def current_thumbprint(self) -> str:
        certificate = self.current()
        return certificate.thumbprint if certificate else ""

    def show_details(self, certificate: CertificateInfo, message: str) -> None:
        self.details.setText(
            f"CNPJ: {certificate.masked_cnpj} | Emissor: {certificate.issuer} | "
            f"Validade: {certificate.valid_to.astimezone().strftime('%d/%m/%Y')} | {message}"
        )


class CatalogResultsTable(QTableWidget):
    HEADERS = (
        "Emissão",
        "Número",
        "Prestador",
        "Tomador",
        "Valor",
        "Situação",
        "XML",
        "DANFSe (PDF)",
    )

    def __init__(self) -> None:
        super().__init__(0, len(self.HEADERS))
        self.setHorizontalHeaderLabels(self.HEADERS)
        self.setAlternatingRowColors(True)
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)

    def set_documents(self, documents: tuple[CatalogDocument, ...]) -> None:
        self.setRowCount(len(documents))
        for row, document in enumerate(documents):
            values = (
                document.issue_date.strftime("%d/%m/%Y") if document.issue_date else "—",
                document.document_number or "—",
                document.issuer_name or document.issuer_cnpj or "—",
                document.recipient_name or document.recipient_cnpj or "—",
                (f"R$ {document.service_value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") if document.service_value is not None else "—"),
                document.situation or ("Cancelada" if document.is_cancelled else "Ativa"),
                "Em cache" if document.xml_cache_path else "Indisponível",
                "Em cache" if document.official_pdf_cache_path else "Indisponível",
            )
            for column, value in enumerate(values):
                self.setItem(row, column, QTableWidgetItem(value))


class CatalogMainWindow(QMainWindow):
    def __init__(self, controller, settings_repository: SettingsRepository, *, environment: str):
        super().__init__()
        self.controller = controller
        self.settings_repository = settings_repository
        self.environment = environment
        self._certificate_verified = False
        self._last_report: Path | None = None
        self._last_destination: Path | None = None
        self.setWindowTitle("Fiscal Downloader")
        self.setMinimumSize(1040, 780)

        title = QLabel("Fiscal Downloader")
        title.setObjectName("title")
        environment_label = QLabel(
            "Ambiente: Homologação" if environment == "homologacao" else "Ambiente: Produção"
        )
        self.certificate_panel = CertificatePanel()
        self.filter_group = self._build_filters()
        self.destination_group = self._build_destination()
        self.coverage_label = QLabel("Cobertura: ainda não sincronizada.")
        self.coverage_label.setWordWrap(True)
        self.results_count = QLabel("0 notas no período")
        self.results = CatalogResultsTable()
        self.progress_label = QLabel("Nenhuma operação em andamento.")
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)

        self.execute_button = QPushButton("Consultar e Baixar")
        self.execute_button.setToolTip(
            "Consulta somente o catálogo local; não chama a distribuição do ADN."
        )
        self.update_button = QPushButton("Atualizar catálogo")
        self.update_button.setToolTip(
            "Consome sequencialmente os novos lotes oficiais até o fim disponível."
        )
        self.cancel_button = QPushButton("Cancelar")
        self.open_folder_button = QPushButton("Abrir pasta")
        self.report_button = QPushButton("Ver relatório")
        self.execute_button.setEnabled(False)
        self.update_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        self.open_folder_button.setEnabled(False)
        self.report_button.setEnabled(False)

        actions = QHBoxLayout()
        actions.addWidget(self.execute_button)
        actions.addWidget(self.update_button)
        actions.addWidget(self.cancel_button)
        actions.addStretch(1)
        actions.addWidget(self.open_folder_button)
        actions.addWidget(self.report_button)

        content = QWidget()
        layout = QVBoxLayout(content)
        heading = QHBoxLayout()
        heading.addWidget(title)
        heading.addStretch(1)
        heading.addWidget(environment_label)
        layout.addLayout(heading)
        layout.addWidget(self.certificate_panel)
        layout.addWidget(self.filter_group)
        layout.addWidget(self.destination_group)
        layout.addWidget(self.coverage_label)
        layout.addLayout(actions)
        layout.addWidget(self.results_count)
        layout.addWidget(self.results, 1)
        layout.addWidget(self.progress_label)
        layout.addWidget(self.progress)
        self.setCentralWidget(content)
        self.statusBar().showMessage("Selecione e verifique o certificado.")
        self._connect_signals()
        self._restore_destination()
        self._apply_style()
        self.controller.load_certificates()

    def _build_filters(self) -> QGroupBox:
        group = QGroupBox("Consulta local por período")
        today = QDate.currentDate()
        self.received_radio = QRadioButton("Notas Recebidas")
        self.issued_radio = QRadioButton("Notas Emitidas")
        self.received_radio.setChecked(True)
        self.date_from = QDateEdit(today.addDays(-6))
        self.date_to = QDateEdit(today)
        self.date_from.setCalendarPopup(True)
        self.date_to.setCalendarPopup(True)
        self.format_combo = QComboBox()
        self.format_combo.addItem("XML", ("xml",))
        self.format_combo.addItem("DANFSe (PDF)", ("pdf",))
        self.format_combo.addItem("XML + DANFSe (PDF)", ("xml", "pdf"))
        self.cancelled_checkbox = QCheckBox("Incluir canceladas")
        self.cancelled_checkbox.setChecked(True)
        shortcuts = (
            ("Hoje", today, today),
            ("Ontem", today.addDays(-1), today.addDays(-1)),
            ("Últimos 7 dias", today.addDays(-6), today),
            ("Mês atual", QDate(today.year(), today.month(), 1), today),
        )
        layout = QGridLayout(group)
        layout.addWidget(self.received_radio, 0, 0)
        layout.addWidget(self.issued_radio, 0, 1)
        layout.addWidget(QLabel("Data Inicial"), 1, 0)
        layout.addWidget(self.date_from, 1, 1)
        layout.addWidget(QLabel("Data Final"), 1, 2)
        layout.addWidget(self.date_to, 1, 3)
        for index, (label, start, end) in enumerate(shortcuts):
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, a=start, b=end: self._set_dates(a, b))
            layout.addWidget(button, 2, index)
        layout.addWidget(QLabel("Formato"), 3, 0)
        layout.addWidget(self.format_combo, 3, 1)
        layout.addWidget(self.cancelled_checkbox, 3, 2, 1, 2)
        return group

    def _build_destination(self) -> QGroupBox:
        group = QGroupBox("Destino e organização")
        self.destination_label = QLabel("Nenhuma pasta escolhida.")
        self.destination_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.choose_destination_button = QPushButton("Escolher pasta")
        self.separate_status = QCheckBox("Separar ativas e canceladas")
        self.period_folder = QCheckBox("Criar pasta do período")
        self.separate_formats = QCheckBox("Separar XML e PDF")
        for checkbox in (self.separate_status, self.period_folder, self.separate_formats):
            checkbox.setChecked(True)
        layout = QGridLayout(group)
        layout.addWidget(self.destination_label, 0, 0, 1, 3)
        layout.addWidget(self.choose_destination_button, 0, 3)
        layout.addWidget(self.separate_status, 1, 0)
        layout.addWidget(self.period_folder, 1, 1)
        layout.addWidget(self.separate_formats, 1, 2)
        return group

    def _connect_signals(self) -> None:
        self.certificate_panel.refresh_button.clicked.connect(self.controller.load_certificates)
        self.certificate_panel.verify_button.clicked.connect(self._verify_certificate)
        self.certificate_panel.combo.currentIndexChanged.connect(self._certificate_changed)
        self.choose_destination_button.clicked.connect(self._choose_destination)
        self.execute_button.clicked.connect(self._execute)
        self.update_button.clicked.connect(self._update_catalog)
        self.cancel_button.clicked.connect(self.controller.cancel)
        self.open_folder_button.clicked.connect(self._open_destination)
        self.report_button.clicked.connect(self._open_report)
        self.controller.certificates_loaded.connect(self._certificates_loaded)
        self.controller.certificate_verified.connect(self._certificate_verified_result)
        self.controller.catalog_coverage_loaded.connect(self._catalog_coverage_loaded)
        self.controller.operation_started.connect(self._operation_started)
        self.controller.progress_changed.connect(self._progress_changed)
        self.controller.operation_completed.connect(self._operation_completed)
        self.controller.operation_failed.connect(self._operation_failed)

    def _certificates_loaded(self, value: object) -> None:
        certificates = tuple(item for item in (value or ()) if isinstance(item, CertificateInfo))
        self.certificate_panel.set_certificates(certificates)
        self._certificate_changed()

    def _certificate_changed(self) -> None:
        self._certificate_verified = False
        self.execute_button.setEnabled(False)
        self.update_button.setEnabled(False)
        certificate = self.certificate_panel.current()
        if certificate:
            self.certificate_panel.show_details(certificate, certificate.status_label)

    def _verify_certificate(self) -> None:
        thumbprint = self.certificate_panel.current_thumbprint()
        if not thumbprint:
            QMessageBox.warning(self, "Certificado", "Selecione um certificado.")
            return
        self.controller.verify_certificate(thumbprint)

    def _certificate_verified_result(self, validation: object) -> None:
        valid = bool(getattr(validation, "valid", False))
        certificate = getattr(validation, "certificate", None)
        message = str(getattr(validation, "message", "Certificado inválido."))
        if isinstance(certificate, CertificateInfo):
            self.certificate_panel.show_details(certificate, message)
        self._certificate_verified = valid
        self.execute_button.setEnabled(valid)
        self.update_button.setEnabled(valid)
        self.statusBar().showMessage(message)
        if not valid:
            QMessageBox.warning(self, "Certificado", message)

    def _catalog_coverage_loaded(self, coverage: object) -> None:
        if not isinstance(coverage, CatalogCoverage):
            self.coverage_label.setText(
                "Catálogo ainda não carregado. Use Atualizar catálogo uma vez."
            )
            return
        timestamp = (
            coverage.last_sync_at.astimezone().strftime("%d/%m/%Y %H:%M")
            if coverage.last_sync_at
            else "data desconhecida"
        )
        if coverage.initial_load_completed and coverage.continuous:
            self.coverage_label.setText(
                f"Carga inicial concluída; filtros usam somente o catálogo local. "
                f"Última atualização em {timestamp}."
            )
        else:
            self.coverage_label.setText(
                f"Carga inicial parcial; atualize o catálogo para completar. "
                f"Última atualização em {timestamp}."
            )

    def _choose_destination(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            "Escolher pasta de destino",
            str(self._last_destination or ""),
        )
        if not selected:
            return
        validation = validate_writable_destination(selected)
        if not validation.valid:
            QMessageBox.warning(self, "Pasta indisponível", validation.message)
            return
        self._last_destination = validation.path
        self.destination_label.setText(str(validation.path))
        self.settings_repository.set("last_destination", str(validation.path))
        self.open_folder_button.setEnabled(True)

    def _restore_destination(self) -> None:
        saved = self.settings_repository.get("last_destination")
        if saved:
            self._last_destination = Path(saved)
            self.destination_label.setText(saved)
            self.open_folder_button.setEnabled(True)

    def _request(self) -> CatalogQueryRequest:
        if not self._last_destination:
            raise ValueError("Escolha uma pasta de destino.")
        start = self.date_from.date()
        end = self.date_to.date()
        return CatalogQueryRequest(
            direction=(
                DocumentDirection.RECEIVED
                if self.received_radio.isChecked()
                else DocumentDirection.ISSUED
            ),
            date_from=date(start.year(), start.month(), start.day()),
            date_to=date(end.year(), end.month(), end.day()),
            formats=tuple(self.format_combo.currentData()),
            include_cancelled=self.cancelled_checkbox.isChecked(),
            destination=self._last_destination,
            separate_status=self.separate_status.isChecked(),
            create_period_folder=self.period_folder.isChecked(),
            separate_formats=self.separate_formats.isChecked(),
        )

    def _execute(self) -> None:
        try:
            request = self._request()
            request.validate()
        except ValueError as exc:
            QMessageBox.warning(self, "Dados incompletos", str(exc))
            return
        self.controller.execute(self.certificate_panel.current_thumbprint(), request)

    def _update_catalog(self) -> None:
        self.controller.update_catalog(self.certificate_panel.current_thumbprint())

    def _operation_started(self, label: str) -> None:
        self.filter_group.setEnabled(False)
        self.destination_group.setEnabled(False)
        self.execute_button.setEnabled(False)
        self.update_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.progress.setRange(0, 0)
        self.progress_label.setText(label)
        self.statusBar().showMessage(label)

    def _progress_changed(self, stage: str, current: int, total: int) -> None:
        self.progress_label.setText(stage)
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(min(current, total))
        else:
            self.progress.setRange(0, 0)
        self.statusBar().showMessage(stage)

    def _finish_controls(self) -> None:
        self.filter_group.setEnabled(True)
        self.destination_group.setEnabled(True)
        self.execute_button.setEnabled(self._certificate_verified)
        self.update_button.setEnabled(self._certificate_verified)
        self.cancel_button.setEnabled(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(100)

    def _operation_completed(self, result: object) -> None:
        self._finish_controls()
        if isinstance(result, UpdateSummary):
            coverage = result.coverage
            if coverage and coverage.initial_load_completed and coverage.continuous:
                self.coverage_label.setText(
                    "Carga inicial concluída; filtros usam somente o catálogo local. "
                    f"Última atualização em {coverage.last_sync_at.astimezone().strftime('%d/%m/%Y %H:%M')}."
                )
            elif coverage and coverage.last_sync_at:
                self.coverage_label.setText(
                    "Carga inicial parcial; atualize novamente para completar. "
                    f"Última atualização em {coverage.last_sync_at.astimezone().strftime('%d/%m/%Y %H:%M')}."
                )
            else:
                self.coverage_label.setText("Cobertura ainda não pôde ser confirmada.")
            self.progress_label.setText("Catálogo atualizado.")
            return
        if not isinstance(result, WorkflowSummary):
            return
        self.results.set_documents(result.documents)
        self.results_count.setText(f"{len(result.documents)} notas no período")
        self.coverage_label.setText(result.coverage.message)
        self._last_report = result.report_path
        self.report_button.setEnabled(True)
        message = (
            f"Concluído: {result.export.saved} arquivos salvos, "
            f"{result.export.existing} já existentes, {result.export.unavailable} indisponíveis "
            f"e {result.export.failed} falhas."
        )
        if result.coverage.status != CoverageStatus.FULL:
            message += " A cobertura do período não é completa."
        self.progress_label.setText(message)
        self.statusBar().showMessage(message)

    def _operation_failed(self, error_type: str, message: str) -> None:
        self._finish_controls()
        self.progress_label.setText("Operação não concluída.")
        if error_type == "AdnRateLimitError":
            QMessageBox.warning(self, "Pausa solicitada", message)
        else:
            QMessageBox.warning(self, "Operação não concluída", message)

    def _open_destination(self) -> None:
        if self._last_destination:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_destination)))

    def _open_report(self) -> None:
        if self._last_report:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_report)))

    def _set_dates(self, start: QDate, end: QDate) -> None:
        self.date_from.setDate(start)
        self.date_to.setDate(end)

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow { background: #f4f6f8; }
            QLabel#title { font-size: 25px; font-weight: 700; color: #17324d; }
            QGroupBox { background: white; border: 1px solid #d5dde5; border-radius: 6px;
                        margin-top: 10px; padding-top: 10px; font-weight: 600; }
            QPushButton { min-height: 28px; padding: 2px 10px; }
            QTableWidget { background: white; }
            """
        )

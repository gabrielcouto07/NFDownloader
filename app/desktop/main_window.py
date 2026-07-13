"""Main window for the assisted Fiscal Downloader workflow."""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.desktop.widgets.connection_panel import ConnectionPanel
from app.desktop.widgets.destination_panel import DestinationPanel
from app.desktop.widgets.filter_panel import FilterPanel
from app.desktop.widgets.progress_panel import ProgressPanel
from app.desktop.widgets.result_table import ResultTable
from app.domain.enums import PortalStatus
from app.downloads.destination import validate_writable_destination
from app.persistence.repositories import SettingsRepository


logger = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    def __init__(self, portal_controller, settings_repository: SettingsRepository):
        super().__init__()
        self.portal_controller = portal_controller
        self.settings_repository = settings_repository
        self.setWindowTitle("Fiscal Downloader")
        self.setMinimumSize(980, 760)

        title = QLabel("Fiscal Downloader")
        title.setObjectName("title")
        title.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.connection_panel = ConnectionPanel()
        self.filter_panel = FilterPanel()
        self.filter_panel.set_controls_enabled(False)
        self.destination_panel = DestinationPanel()
        self.result_table = ResultTable()
        self.result_count = QLabel("0 notas encontradas")
        self.query_button = QPushButton("Consultar notas")
        self.query_button.setEnabled(False)
        self.query_button.setToolTip(
            "Disponível quando o Dashboard autenticado for reconhecido."
        )
        self.select_all_button = QPushButton("Selecionar todas")
        self.clear_selection_button = QPushButton("Limpar seleção")
        self.select_all_button.setEnabled(False)
        self.clear_selection_button.setEnabled(False)
        self.progress_panel = ProgressPanel()

        action_row = QHBoxLayout()
        action_row.addWidget(self.query_button)
        action_row.addStretch(1)
        action_row.addWidget(self.result_count)
        action_row.addWidget(self.select_all_button)
        action_row.addWidget(self.clear_selection_button)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.addWidget(title)
        layout.addWidget(self.connection_panel)
        layout.addWidget(self.filter_panel)
        layout.addWidget(self.destination_panel)
        layout.addLayout(action_row)
        layout.addWidget(self.result_table, 1)
        layout.addWidget(self.progress_panel)
        self.setCentralWidget(content)
        self.statusBar().showMessage("Abra o portal para começar.")
        self._apply_style()
        self._connect_signals()
        self._restore_destination()

    def _connect_signals(self) -> None:
        self.connection_panel.open_requested.connect(self._open_portal)
        self.connection_panel.close_requested.connect(self._close_portal)
        self.connection_panel.check_requested.connect(self.portal_controller.check_session)
        self.connection_panel.clear_requested.connect(self._confirm_clear_session)
        self.destination_panel.choose_requested.connect(self._choose_destination)
        self.portal_controller.status_changed.connect(self._on_portal_status)
        self.portal_controller.message_changed.connect(self._show_status_message)
        self.portal_controller.failed.connect(self._show_error)
        self.portal_controller.error_occurred.connect(self._show_worker_error)
        self.portal_controller.browser_opened.connect(
            lambda: self.connection_panel.set_browser_open(True)
        )
        self.portal_controller.authentication_detected.connect(self._on_authenticated)
        self.portal_controller.authentication_failed.connect(self._on_authentication_failed)
        self.portal_controller.session_expired.connect(self._on_session_expired)
        self.query_button.clicked.connect(self._explain_query_boundary)

    def _open_portal(self) -> None:
        logger.info("Clique Abrir Portal recebido pela MainWindow.")
        self.connection_panel.set_browser_open(True)
        self.portal_controller.open_portal()

    def _close_portal(self) -> None:
        logger.info("Clique Fechar Portal recebido pela MainWindow.")
        self.portal_controller.close_portal()

    def _restore_destination(self) -> None:
        saved = self.settings_repository.get("last_destination")
        if saved:
            self.destination_panel.set_path(saved)

    def _choose_destination(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            "Escolher pasta de destino",
            self.destination_panel.path(),
        )
        if not selected:
            return
        validation = validate_writable_destination(selected)
        if not validation.valid:
            QMessageBox.warning(self, "Pasta indisponível", validation.message)
            return
        normalized = str(validation.path)
        self.destination_panel.set_path(normalized)
        self.settings_repository.set("last_destination", normalized)
        self.statusBar().showMessage("Pasta de destino pronta para uso.")

    def _on_portal_status(self, status: str) -> None:
        self.connection_panel.set_status(status)
        if status == PortalStatus.CLOSED.value:
            self.connection_panel.set_browser_open(False)
            self.filter_panel.set_controls_enabled(False)
            self.query_button.setEnabled(False)
        elif status == PortalStatus.AUTHENTICATED_DASHBOARD.value:
            self._on_authenticated()
        else:
            self.connection_panel.set_browser_open(True)

    def _on_authenticated(self) -> None:
        logger.info("Signal authentication_detected recebido pela MainWindow.")
        self.connection_panel.set_authenticated()
        self.filter_panel.set_controls_enabled(True)
        self.query_button.setEnabled(True)
        message = "Painel autenticado detectado. Filtros liberados."
        self.connection_panel.set_message(message)
        self.statusBar().showMessage(message)
        logger.info("Filtros e Consultar notas habilitados após autenticação.")

    def _on_authentication_failed(self, message: str) -> None:
        self.filter_panel.set_controls_enabled(False)
        self.query_button.setEnabled(False)
        self.statusBar().showMessage(message)

    def _on_session_expired(self, message: str) -> None:
        self.filter_panel.set_controls_enabled(False)
        self.query_button.setEnabled(False)
        self.statusBar().showMessage(message)

    def _explain_query_boundary(self) -> None:
        self.statusBar().showMessage(
            "Consulta não executada: nesta correção, navegue manualmente no portal."
        )

    def _confirm_clear_session(self) -> None:
        response = QMessageBox.warning(
            self,
            "Limpar sessão",
            "Feche o portal antes de continuar. A sessão local do navegador será apagada. "
            "Deseja prosseguir?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if response == QMessageBox.StandardButton.Yes:
            self.portal_controller.clear_session()

    def _show_status_message(self, message: str) -> None:
        self.connection_panel.set_message(message)
        self.statusBar().showMessage(message)

    def _show_error(self, message: str) -> None:
        self.statusBar().showMessage(message)
        QMessageBox.warning(self, "Fiscal Downloader", message)

    def _show_worker_error(self, message: str, details: str) -> None:
        del details  # Full sanitized traceback remains in logs/desktop_crash.log.
        self.statusBar().showMessage(message)
        QMessageBox.critical(self, "Erro interno do portal", message)

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow { background: #f4f6f8; }
            QLabel#title { font-size: 24px; font-weight: 700; color: #183153; padding: 6px; }
            QLabel#portalStatus { font-weight: 700; color: #145a32; }
            QGroupBox { background: white; border: 1px solid #d8dee6; border-radius: 6px;
                        margin-top: 10px; padding: 12px; font-weight: 600; }
            QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 5px; }
            QPushButton { padding: 7px 12px; }
            QLineEdit, QDateEdit, QComboBox { padding: 5px; }
            """
        )

    def closeEvent(self, event) -> None:
        logger.info("MainWindow.closeEvent chamado por encerramento explícito da interface.")
        self.portal_controller.shutdown()
        super().closeEvent(event)

"""Main window for the assisted Fiscal Downloader workflow."""

from __future__ import annotations

import logging
from pathlib import Path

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
from app.domain.note import PortalNote
from app.domain.operation import DestinationOptions, DownloadSelection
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
        self.download_button = QPushButton("Baixar selecionadas")
        self.download_button.setEnabled(False)
        self.select_all_button = QPushButton("Selecionar todas")
        self.clear_selection_button = QPushButton("Limpar seleção")
        self.select_all_button.setEnabled(False)
        self.clear_selection_button.setEnabled(False)
        self.progress_panel = ProgressPanel()

        action_row = QHBoxLayout()
        action_row.addWidget(self.query_button)
        action_row.addWidget(self.download_button)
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
        self._last_query_filters = None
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
        self.portal_controller.user_action_required.connect(self._on_user_action_required)
        self.query_button.clicked.connect(self._on_query_requested)
        self.download_button.clicked.connect(self._on_download_requested)
        self.select_all_button.clicked.connect(self.result_table.select_all_rows)
        self.clear_selection_button.clicked.connect(self.result_table.clearSelection)
        self.result_table.itemSelectionChanged.connect(self._update_download_button)
        self.portal_controller.query_started.connect(self._on_query_started)
        self.portal_controller.query_status_changed.connect(self._on_query_status)
        self.portal_controller.query_progress.connect(self._on_query_progress)
        self.portal_controller.query_completed.connect(self._on_query_completed)
        self.portal_controller.query_empty.connect(self._on_query_empty)
        self.portal_controller.query_failed.connect(self._on_query_failed)
        self.portal_controller.query_cancelled.connect(self._on_query_cancelled)
        self.portal_controller.download_started.connect(self._on_download_started)
        self.portal_controller.download_status_changed.connect(self._on_download_status)
        self.portal_controller.download_progress.connect(self._on_download_progress)
        self.portal_controller.download_item_completed.connect(
            self._on_download_item_completed
        )
        self.portal_controller.download_completed.connect(self._on_download_completed)
        self.portal_controller.download_failed.connect(self._on_download_failed)
        self.portal_controller.download_cancelled.connect(self._on_download_cancelled)
        self.progress_panel.cancel_requested.connect(
            self.portal_controller.cancel_operation
        )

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
            self.download_button.setEnabled(False)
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
        self.download_button.setEnabled(False)
        self.statusBar().showMessage(message)

    def _on_session_expired(self, message: str) -> None:
        self.filter_panel.set_controls_enabled(False)
        self.query_button.setEnabled(False)
        self.download_button.setEnabled(False)
        self.statusBar().showMessage(message)

    def _on_query_requested(self) -> None:
        try:
            filters = self.filter_panel.filters()
        except ValueError as exc:
            QMessageBox.warning(self, "Período inválido", str(exc))
            return
        logger.info(
            "Consulta solicitada pela interface: %s %s..%s.",
            filters.direction.value,
            filters.date_from.isoformat(),
            filters.date_to.isoformat(),
        )
        self._last_query_filters = filters
        self.portal_controller.query_notes(filters)

    def _on_download_requested(self) -> None:
        notes = self.result_table.selected_notes()
        if not notes:
            QMessageBox.warning(
                self,
                "Nenhuma nota selecionada",
                "Selecione ao menos uma nota na tabela.",
            )
            return
        if self._last_query_filters is None:
            QMessageBox.warning(
                self,
                "Consulta necessária",
                "Consulte as notas novamente antes de baixar.",
            )
            return
        validation = validate_writable_destination(self.destination_panel.path())
        if not validation.valid or validation.path is None:
            QMessageBox.warning(self, "Pasta indisponível", validation.message)
            return
        selection = DownloadSelection(
            filters=self._last_query_filters,
            notes=tuple(notes),
            destination=DestinationOptions(Path(validation.path)),
        )
        self.portal_controller.download_notes(selection)

    def _update_download_button(self) -> None:
        self.download_button.setEnabled(bool(self.result_table.selected_notes()))

    def _on_query_started(self) -> None:
        self.filter_panel.set_controls_enabled(False)
        self.destination_panel.setEnabled(False)
        self.query_button.setEnabled(False)
        self.download_button.setEnabled(False)
        self.select_all_button.setEnabled(False)
        self.clear_selection_button.setEnabled(False)
        self.progress_panel.current_note.setText("Consultando notas...")
        self.progress_panel.progress.setRange(0, 0)
        self.progress_panel.set_operation_active(True)
        self.statusBar().showMessage("Consultando notas...")

    def _on_query_status(self, message: str) -> None:
        self.progress_panel.current_note.setText(message)
        self.statusBar().showMessage(message)

    def _on_query_progress(self, page: int, total: int) -> None:
        self.progress_panel.current_note.setText(
            f"Página {page} lida; {total} notas acumuladas."
        )

    def _finish_query_controls(self) -> None:
        self.filter_panel.set_controls_enabled(True)
        self.destination_panel.setEnabled(True)
        self.query_button.setEnabled(True)
        self.download_button.setEnabled(bool(self.result_table.selected_notes()))
        self.progress_panel.progress.setRange(0, 100)
        self.progress_panel.progress.setValue(100)
        self.progress_panel.set_operation_active(False)

    def _on_user_action_required(self, message: str) -> None:
        self.progress_panel.current_note.setText(message)
        self.statusBar().showMessage(message)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("Ação necessária no navegador")
        box.setText(message)
        box.setInformativeText(
            "O aplicativo permanecerá aberto e retomará quando o portal liberar a operação."
        )
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.setModal(False)
        box.show()
        self._user_action_message = box

    def _on_query_completed(self, notes: object) -> None:
        note_list = [note for note in (notes or []) if isinstance(note, PortalNote)]
        self.result_table.set_notes(note_list)
        self.result_count.setText(f"{len(note_list)} notas encontradas")
        self.select_all_button.setEnabled(bool(note_list))
        self.clear_selection_button.setEnabled(bool(note_list))
        self.download_button.setEnabled(False)
        self._finish_query_controls()
        self.progress_panel.current_note.setText("Consulta concluída.")
        self.statusBar().showMessage(f"{len(note_list)} notas encontradas.")

    def _on_query_empty(self) -> None:
        self.result_table.clear_notes()
        self.result_count.setText("0 notas encontradas")
        self.select_all_button.setEnabled(False)
        self.clear_selection_button.setEnabled(False)
        self.download_button.setEnabled(False)
        self._finish_query_controls()
        self.progress_panel.current_note.setText("Nenhuma nota encontrada.")
        self.statusBar().showMessage("Nenhuma nota encontrada no período informado.")

    def _on_query_failed(self, error_type: str, message: str) -> None:
        self._finish_query_controls()
        self.progress_panel.current_note.setText("Consulta não concluída.")
        self.statusBar().showMessage(message)
        if "SessionExpired" in error_type:
            self._on_session_expired("A sessão do portal expirou. Faça login novamente.")
        elif "Captcha" in error_type:
            QMessageBox.warning(
                self,
                "Verificação necessária",
                "Resolva a verificação no navegador e tente novamente.",
            )
        elif "Layout" in error_type:
            QMessageBox.warning(
                self,
                "Portal alterado",
                "A estrutura da página parece ter mudado.",
            )
        else:
            QMessageBox.warning(self, "Consulta não concluída", message)

    def _on_query_cancelled(self) -> None:
        self._finish_query_controls()
        self.progress_panel.current_note.setText("Consulta cancelada.")
        self.statusBar().showMessage("Consulta cancelada pelo operador.")

    def _on_download_started(self, total: int) -> None:
        self.filter_panel.set_controls_enabled(False)
        self.destination_panel.setEnabled(False)
        self.query_button.setEnabled(False)
        self.download_button.setEnabled(False)
        self.select_all_button.setEnabled(False)
        self.clear_selection_button.setEnabled(False)
        self.progress_panel.progress.setRange(0, max(1, total))
        self.progress_panel.progress.setValue(0)
        self.progress_panel.current_note.setText("Preparando downloads...")
        self.progress_panel.set_operation_active(True)
        self.statusBar().showMessage("Preparando downloads...")

    def _on_download_status(self, message: str) -> None:
        self.progress_panel.current_note.setText(message)
        self.statusBar().showMessage(message)

    def _on_download_progress(self, current: int, total: int) -> None:
        self.progress_panel.progress.setRange(0, max(1, total))
        self.progress_panel.progress.setValue(current)
        self.progress_panel.current_note.setText(
            f"{current} de {total} notas processadas."
        )

    def _on_download_item_completed(self, result: object) -> None:
        from app.portal.download_service import NoteDownloadResult

        if isinstance(result, NoteDownloadResult):
            self.result_table.update_download_result(result)

    def _finish_download_controls(self) -> None:
        has_notes = self.result_table.rowCount() > 0
        self.filter_panel.set_controls_enabled(True)
        self.destination_panel.setEnabled(True)
        self.query_button.setEnabled(True)
        self.download_button.setEnabled(bool(self.result_table.selected_notes()))
        self.select_all_button.setEnabled(has_notes)
        self.clear_selection_button.setEnabled(has_notes)
        self.progress_panel.set_operation_active(False)

    def _on_download_completed(self, result: object) -> None:
        self._finish_download_controls()
        saved = int(getattr(result, "saved", 0))
        existing = int(getattr(result, "existing", 0))
        unavailable = int(getattr(result, "unavailable", 0))
        failed = int(getattr(result, "failed", 0))
        message = (
            f"Download concluído: {saved} salvos, {existing} já existentes, "
            f"{unavailable} indisponíveis e {failed} falhas."
        )
        self.progress_panel.current_note.setText(message)
        self.statusBar().showMessage(message)

    def _on_download_failed(self, error_type: str, message: str) -> None:
        self._finish_download_controls()
        self.progress_panel.current_note.setText("Download não concluído.")
        self.statusBar().showMessage(message)
        if "SessionExpired" in error_type:
            self._on_session_expired(message)
        elif "Captcha" not in error_type:
            QMessageBox.warning(self, "Download não concluído", message)

    def _on_download_cancelled(self) -> None:
        self._finish_download_controls()
        self.progress_panel.current_note.setText("Download cancelado.")
        self.statusBar().showMessage("Download cancelado pelo operador.")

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

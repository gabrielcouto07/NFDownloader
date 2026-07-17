"""Desktop preview table for notes returned by the portal query."""

from decimal import Decimal

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTableWidget, QTableWidgetItem

from app.domain.note import PortalNote
from app.domain.enums import FileStatus
from app.portal.download_service import NoteDownloadResult


class ResultTable(QTableWidget):
    HEADERS = (
        "Data",
        "Número",
        "Emitente",
        "CNPJ",
        "Competência",
        "Valor",
        "Situação",
        "XML",
        "PDF",
    )

    def __init__(self) -> None:
        super().__init__(0, len(self.HEADERS))
        self.setHorizontalHeaderLabels(self.HEADERS)
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self._notes: list[PortalNote] = []

    def set_notes(self, notes: list[PortalNote] | tuple[PortalNote, ...]) -> None:
        self._notes = list(notes)
        self.setRowCount(len(self._notes))
        for row, note in enumerate(self._notes):
            values = (
                self._format_date(note),
                note.note_number or "—",
                note.issuer_name or "—",
                note.issuer_cnpj or "—",
                note.competence or "—",
                self._format_decimal(note.service_value),
                note.situation or "—",
                self._format_available(note.xml_available),
                self._format_available(note.pdf_available),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, note)
                self.setItem(row, column, item)
        self.clearSelection()

    def clear_notes(self) -> None:
        self._notes = []
        self.setRowCount(0)

    def selected_note(self) -> PortalNote | None:
        selected = self.selectionModel().selectedRows()
        if not selected:
            return None
        row = selected[0].row()
        return self._notes[row] if 0 <= row < len(self._notes) else None

    def selected_notes(self) -> list[PortalNote]:
        rows = sorted(index.row() for index in self.selectionModel().selectedRows())
        return [self._notes[row] for row in rows if 0 <= row < len(self._notes)]

    def update_download_result(self, result: NoteDownloadResult) -> None:
        try:
            row = self._notes.index(result.note)
        except ValueError:
            return
        for column, file_result in ((7, result.xml), (8, result.pdf)):
            if file_result is None:
                continue
            item = self.item(row, column) or QTableWidgetItem()
            item.setText(self._format_file_status(file_result.status))
            item.setData(Qt.ItemDataRole.UserRole, result.note)
            if file_result.path is not None:
                item.setToolTip(str(file_result.path))
            elif file_result.error:
                item.setToolTip(file_result.error)
            self.setItem(row, column, item)

    def select_all_rows(self) -> None:
        self.selectAll()

    @staticmethod
    def _format_date(note: PortalNote) -> str:
        if note.generated_at:
            return note.generated_at.strftime("%d/%m/%Y %H:%M")
        if note.issue_date:
            return note.issue_date.strftime("%d/%m/%Y")
        return "—"

    @staticmethod
    def _format_decimal(value: Decimal | None) -> str:
        return f"R$ {value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") if value is not None else "—"

    @staticmethod
    def _format_file_status(status: FileStatus) -> str:
        return {
            FileStatus.PENDING: "Pendente",
            FileStatus.DOWNLOADED: "Salvo",
            FileStatus.ALREADY_EXISTS: "Já existia",
            FileStatus.UNAVAILABLE: "Indisponível",
            FileStatus.INVALID: "Inválido",
            FileStatus.FAILED: "Falhou",
            FileStatus.CANCELLED: "Cancelado",
        }[status]

    @staticmethod
    def _format_available(value: bool | None) -> str:
        if value is True:
            return "Sim"
        if value is False:
            return "Não"
        return "—"

"""Date, direction and format controls prepared for the accompanied next phase."""

from __future__ import annotations

from datetime import date

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QGridLayout,
    QGroupBox,
    QLabel,
    QPushButton,
    QRadioButton,
)

from app.domain.enums import DownloadFormat, NoteDirection
from app.domain.operation import QueryFilters


class FilterPanel(QGroupBox):
    def __init__(self) -> None:
        super().__init__("Consulta")
        today = QDate.currentDate()
        self.received_radio = QRadioButton("Notas Recebidas")
        self.issued_radio = QRadioButton("Notas Emitidas")
        self.received_radio.setChecked(True)
        self.date_from = QDateEdit(today)
        self.date_to = QDateEdit(today)
        self.date_from.setCalendarPopup(True)
        self.date_to.setCalendarPopup(True)
        self.format_combo = QComboBox()
        self.format_combo.addItem("XML", DownloadFormat.XML)
        self.format_combo.addItem("PDF", DownloadFormat.PDF)
        self.format_combo.addItem("XML + PDF", DownloadFormat.BOTH)
        self.cancelled_checkbox = QCheckBox("Incluir notas canceladas")
        self.cancelled_checkbox.setChecked(True)

        self.today_button = QPushButton("Hoje")
        self.yesterday_button = QPushButton("Ontem")
        self.seven_days_button = QPushButton("Últimos 7 dias")
        self.month_button = QPushButton("Mês atual")

        layout = QGridLayout(self)
        layout.addWidget(self.received_radio, 0, 0, 1, 2)
        layout.addWidget(self.issued_radio, 0, 2, 1, 2)
        layout.addWidget(QLabel("Data Inicial"), 1, 0)
        layout.addWidget(self.date_from, 1, 1)
        layout.addWidget(QLabel("Data Final"), 1, 2)
        layout.addWidget(self.date_to, 1, 3)
        layout.addWidget(self.today_button, 2, 0)
        layout.addWidget(self.yesterday_button, 2, 1)
        layout.addWidget(self.seven_days_button, 2, 2)
        layout.addWidget(self.month_button, 2, 3)
        layout.addWidget(QLabel("Formatos"), 3, 0)
        layout.addWidget(self.format_combo, 3, 1)
        layout.addWidget(self.cancelled_checkbox, 3, 2, 1, 2)

        self.today_button.clicked.connect(lambda: self._set_period(today, today))
        self.yesterday_button.clicked.connect(
            lambda: self._set_period(today.addDays(-1), today.addDays(-1))
        )
        self.seven_days_button.clicked.connect(
            lambda: self._set_period(today.addDays(-6), today)
        )
        self.month_button.clicked.connect(
            lambda: self._set_period(QDate(today.year(), today.month(), 1), today)
        )

    def set_controls_enabled(self, enabled: bool) -> None:
        self.setEnabled(enabled)

    def _set_period(self, start: QDate, end: QDate) -> None:
        self.date_from.setDate(start)
        self.date_to.setDate(end)

    def filters(self) -> QueryFilters:
        start = self.date_from.date()
        end = self.date_to.date()
        result = QueryFilters(
            direction=(
                NoteDirection.RECEIVED
                if self.received_radio.isChecked()
                else NoteDirection.ISSUED
            ),
            date_from=date(start.year(), start.month(), start.day()),
            date_to=date(end.year(), end.month(), end.day()),
            file_format=DownloadFormat(self.format_combo.currentData()),
            include_cancelled=self.cancelled_checkbox.isChecked(),
        )
        result.validate()
        return result

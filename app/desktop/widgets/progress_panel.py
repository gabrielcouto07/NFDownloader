"""Responsive operation progress and cancellation controls."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QGroupBox, QLabel, QProgressBar, QPushButton, QVBoxLayout


class ProgressPanel(QGroupBox):
    cancel_requested = Signal()

    def __init__(self) -> None:
        super().__init__("Download")
        self.current_note = QLabel("Nenhuma operação em andamento.")
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.cancel_button = QPushButton("Cancelar")
        self.cancel_button.setEnabled(False)
        layout = QVBoxLayout(self)
        layout.addWidget(self.current_note)
        layout.addWidget(self.progress)
        layout.addWidget(self.cancel_button)
        self.cancel_button.clicked.connect(self.cancel_requested)

    def set_operation_active(self, active: bool) -> None:
        self.cancel_button.setEnabled(active)

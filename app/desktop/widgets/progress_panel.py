"""Progress summary placeholder with no background operation."""

from PySide6.QtWidgets import QGroupBox, QLabel, QProgressBar, QVBoxLayout


class ProgressPanel(QGroupBox):
    def __init__(self) -> None:
        super().__init__("Download")
        self.current_note = QLabel("Nenhuma operação em andamento.")
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        layout = QVBoxLayout(self)
        layout.addWidget(self.current_note)
        layout.addWidget(self.progress)

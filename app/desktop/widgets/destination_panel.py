"""Read-only display for the destination selected by the operator."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QGroupBox, QHBoxLayout, QLineEdit, QPushButton


class DestinationPanel(QGroupBox):
    choose_requested = Signal()

    def __init__(self) -> None:
        super().__init__("Destino")
        self.path_field = QLineEdit()
        self.path_field.setReadOnly(True)
        self.path_field.setPlaceholderText("Escolha uma pasta para salvar os arquivos.")
        self.choose_button = QPushButton("Escolher pasta")
        self.choose_button.setObjectName("chooseDestinationButton")
        layout = QHBoxLayout(self)
        layout.addWidget(self.path_field, 1)
        layout.addWidget(self.choose_button)
        self.choose_button.clicked.connect(self.choose_requested)

    def set_path(self, path: str) -> None:
        self.path_field.setText(path)

    def path(self) -> str:
        return self.path_field.text().strip()

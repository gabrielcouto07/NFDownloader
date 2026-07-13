"""Portal controls and human-readable status."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QGridLayout, QGroupBox, QLabel, QPushButton

from app.domain.enums import PortalStatus


class ConnectionPanel(QGroupBox):
    open_requested = Signal()
    close_requested = Signal()
    check_requested = Signal()
    clear_requested = Signal()

    def __init__(self) -> None:
        super().__init__("Portal")
        self.status_value = QLabel(PortalStatus.CLOSED.value)
        self.status_value.setObjectName("portalStatus")
        self.instructions = QLabel(
            "O login e a seleção do certificado são feitos manualmente no navegador."
        )
        self.instructions.setWordWrap(True)
        self.open_button = QPushButton("Abrir Portal")
        self.close_button = QPushButton("Fechar Portal")
        self.check_button = QPushButton("Verificar sessão")
        self.clear_button = QPushButton("Limpar sessão")
        self.open_button.setObjectName("openPortalButton")
        self.close_button.setObjectName("closePortalButton")
        self.check_button.setObjectName("checkSessionButton")
        self.clear_button.setObjectName("clearSessionButton")
        self.close_button.setEnabled(False)
        self.check_button.setEnabled(False)

        layout = QGridLayout(self)
        layout.addWidget(QLabel("Status:"), 0, 0)
        layout.addWidget(self.status_value, 0, 1, 1, 3)
        layout.addWidget(self.instructions, 1, 0, 1, 4)
        layout.addWidget(self.open_button, 2, 0)
        layout.addWidget(self.close_button, 2, 1)
        layout.addWidget(self.check_button, 2, 2)
        layout.addWidget(self.clear_button, 2, 3)

        self.open_button.clicked.connect(self.open_requested)
        self.close_button.clicked.connect(self.close_requested)
        self.check_button.clicked.connect(self.check_requested)
        self.clear_button.clicked.connect(self.clear_requested)

    def set_status(self, status: str) -> None:
        self.status_value.setText(status)

    def set_message(self, message: str) -> None:
        self.instructions.setText(message)

    def set_browser_open(self, is_open: bool) -> None:
        self.open_button.setEnabled(not is_open)
        self.close_button.setEnabled(is_open)
        self.check_button.setEnabled(is_open)
        self.clear_button.setEnabled(not is_open)

    def set_authenticated(self) -> None:
        self.set_browser_open(True)
        self.status_value.setText(PortalStatus.AUTHENTICATED_DASHBOARD.value)

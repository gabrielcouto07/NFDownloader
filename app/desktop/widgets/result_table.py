"""Empty preview table ready for selectors validated in the next phase."""

from PySide6.QtWidgets import QTableWidget


class ResultTable(QTableWidget):
    HEADERS = ("Data", "Emitente", "CNPJ", "Competência", "Valor", "Situação", "XML", "PDF")

    def __init__(self) -> None:
        super().__init__(0, len(self.HEADERS))
        self.setHorizontalHeaderLabels(self.HEADERS)
        self.setAlternatingRowColors(True)

"""
Serviço de documentos.
Gerencia consultas e operações sobre documentos.
"""

from sqlalchemy.orm import Session
from typing import List, Optional

from app.models import Document
from app.utils import logger


class DocumentService:
    """Serviço de gerenciamento de documentos."""

    def __init__(self, db: Session):
        """
        Inicializa o serviço.

        Args:
            db: Sessão de banco de dados
        """
        self.db = db

    def get_by_access_key(self, access_key: str) -> Optional[Document]:
        """Obtém documento pela chave de acesso."""
        return self.db.query(Document).filter(Document.access_key == access_key).first()

    def get_by_nsu(self, nsu: str) -> Optional[Document]:
        """Obtém documento pelo NSU."""
        return self.db.query(Document).filter(Document.nsu == nsu).first()

    def list_by_issuer(self, cnpj: str, limit: int = 100) -> List[Document]:
        """Lista documentos de um CNPJ emitente."""
        return (
            self.db.query(Document)
            .filter(Document.issuer_cnpj == cnpj)
            .order_by(Document.created_at.desc())
            .limit(limit)
            .all()
        )

    def list_by_status(self, status: str, limit: int = 100) -> List[Document]:
        """Lista documentos por status."""
        return (
            self.db.query(Document)
            .filter(Document.status == status)
            .order_by(Document.created_at.desc())
            .limit(limit)
            .all()
        )

    def count_total(self) -> int:
        """Retorna contagem total de documentos."""
        return self.db.query(Document).count()

    def get_stats(self) -> dict:
        """Retorna estatísticas de documentos."""
        total = self.count_total()
        by_status = {}

        for status in ["pendente", "processado", "erro"]:
            count = self.db.query(Document).filter(Document.status == status).count()
            by_status[status] = count

        return {
            "total": total,
            "by_status": by_status,
        }

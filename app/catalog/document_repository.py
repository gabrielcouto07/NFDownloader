"""Deduplicated local NFS-e catalog and local-only date queries."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from app.catalog.models import CatalogDocument
from app.nfse.models import Classification, DocumentDirection, ParsedNfse
from app.persistence.database import LocalDatabase


class DocumentRepository:
    def __init__(self, database: LocalDatabase):
        self.database = database

    def upsert_nfse(
        self,
        *,
        company_cnpj: str,
        environment: str,
        nsu: int | None,
        parsed: ParsedNfse,
        classification: Classification,
        xml_cache_path: str,
        xml_sha256: str,
    ) -> tuple[int, bool]:
        now = datetime.now(timezone.utc).isoformat()
        with self.database.connect() as connection:
            existing = self._find_existing(
                connection,
                company_cnpj=company_cnpj,
                environment=environment,
                access_key=parsed.access_key,
                official_identifier=parsed.official_identifier,
                xml_sha256=xml_sha256,
                nsu=nsu,
            )
            values = (
                nsu,
                parsed.official_identifier,
                parsed.access_key,
                parsed.document_number,
                parsed.series,
                parsed.issue_date.isoformat() if parsed.issue_date else None,
                parsed.generated_at.isoformat() if parsed.generated_at else None,
                parsed.competence,
                classification.direction.value,
                classification.reason,
                parsed.issuer.cnpj,
                parsed.issuer.name,
                parsed.recipient.cnpj,
                parsed.recipient.name,
                parsed.intermediary.cnpj,
                parsed.intermediary.name,
                str(parsed.service_value) if parsed.service_value is not None else None,
                parsed.situation,
                int(parsed.is_cancelled),
                parsed.municipality,
                xml_cache_path,
                xml_sha256,
                parsed.layout_version,
                int(parsed.ibs_cbs_present),
                now,
            )
            if existing is not None:
                connection.execute(
                    """
                    UPDATE nfse_document SET
                        nsu=COALESCE(?, nsu), official_identifier=COALESCE(?, official_identifier),
                        access_key=COALESCE(?, access_key), document_number=COALESCE(?, document_number),
                        series=COALESCE(?, series), issue_date=COALESCE(?, issue_date),
                        generated_at=COALESCE(?, generated_at), competence=COALESCE(?, competence),
                        direction=?, classification_reason=?, issuer_cnpj=COALESCE(?, issuer_cnpj),
                        issuer_name=COALESCE(?, issuer_name), recipient_cnpj=COALESCE(?, recipient_cnpj),
                        recipient_name=COALESCE(?, recipient_name), intermediary_cnpj=COALESCE(?, intermediary_cnpj),
                        intermediary_name=COALESCE(?, intermediary_name), service_value=COALESCE(?, service_value),
                        situation=COALESCE(?, situation), is_cancelled=MAX(is_cancelled, ?),
                        municipality=COALESCE(?, municipality), xml_cache_path=?, xml_sha256=?,
                        layout_version=COALESCE(?, layout_version), ibs_cbs_present=MAX(ibs_cbs_present, ?),
                        processing_status='processed', updated_at=?
                    WHERE id=?
                    """,
                    values + (int(existing["id"]),),
                )
                return int(existing["id"]), False
            cursor = connection.execute(
                """
                INSERT INTO nfse_document(
                    company_cnpj, environment, nsu, document_type, official_identifier,
                    access_key, document_number, series, issue_date, generated_at, competence,
                    direction, classification_reason, issuer_cnpj, issuer_name,
                    recipient_cnpj, recipient_name, intermediary_cnpj, intermediary_name,
                    service_value, situation, is_cancelled, municipality, xml_cache_path,
                    xml_sha256, layout_version, ibs_cbs_present, processing_status,
                    created_at, updated_at
                ) VALUES (?, ?, ?, 'NFSE', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'processed', ?, ?)
                """,
                (
                    company_cnpj,
                    environment,
                    *values[:-1],
                    now,
                    now,
                ),
            )
            return int(cursor.lastrowid), True

    def mark_cancelled(
        self,
        company_cnpj: str,
        environment: str,
        access_key: str,
        *,
        situation: str = "CANCELADA",
    ) -> bool:
        with self.database.connect() as connection:
            updated = connection.execute(
                """
                UPDATE nfse_document SET is_cancelled=1, situation=?, updated_at=?
                WHERE company_cnpj=? AND environment=? AND access_key=?
                """,
                (
                    situation,
                    datetime.now(timezone.utc).isoformat(),
                    company_cnpj,
                    environment,
                    access_key,
                ),
            ).rowcount
        return bool(updated)

    def update_pdf(self, document_id: int, path: str, sha256: str) -> None:
        with self.database.connect() as connection:
            connection.execute(
                """
                UPDATE nfse_document SET official_pdf_cache_path=?, pdf_sha256=?, updated_at=?
                WHERE id=?
                """,
                (path, sha256, datetime.now(timezone.utc).isoformat(), document_id),
            )

    def query_by_period(
        self,
        *,
        company_cnpj: str,
        environment: str,
        direction: DocumentDirection,
        date_from: date,
        date_to: date,
        include_cancelled: bool,
    ) -> tuple[CatalogDocument, ...]:
        if date_from > date_to:
            raise ValueError("A data inicial não pode ser posterior à data final.")
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM nfse_document
                WHERE company_cnpj=? AND environment=? AND direction=?
                  AND issue_date >= ? AND issue_date <= ?
                  AND (? = 1 OR is_cancelled = 0)
                ORDER BY issue_date, document_number, id
                """,
                (
                    company_cnpj,
                    environment,
                    direction.value,
                    date_from.isoformat(),
                    date_to.isoformat(),
                    int(include_cancelled),
                ),
            ).fetchall()
        return tuple(self._from_row(row) for row in rows)

    def get(self, document_id: int) -> CatalogDocument | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM nfse_document WHERE id=?", (document_id,)
            ).fetchone()
        return self._from_row(row) if row else None

    @staticmethod
    def _find_existing(
        connection,
        *,
        company_cnpj: str,
        environment: str,
        access_key: str | None,
        official_identifier: str | None,
        xml_sha256: str,
        nsu: int | None,
    ):
        base = "company_cnpj=? AND environment=?"
        common = (company_cnpj, environment)
        for clause, value in (
            ("access_key=?", access_key),
            ("official_identifier=?", official_identifier),
            ("xml_sha256=?", xml_sha256),
        ):
            if value:
                row = connection.execute(
                    f"SELECT * FROM nfse_document WHERE {base} AND {clause} LIMIT 1",
                    common + (value,),
                ).fetchone()
                if row:
                    return row
        if nsu is not None:
            return connection.execute(
                f"SELECT * FROM nfse_document WHERE {base} AND nsu=? AND document_type='NFSE' LIMIT 1",
                common + (nsu,),
            ).fetchone()
        return None

    @staticmethod
    def _from_row(row) -> CatalogDocument:
        try:
            direction = DocumentDirection(str(row["direction"]))
        except ValueError:
            direction = DocumentDirection.UNDEFINED
        return CatalogDocument(
            id=int(row["id"]),
            company_cnpj=str(row["company_cnpj"]),
            environment=str(row["environment"]),
            nsu=int(row["nsu"]) if row["nsu"] is not None else None,
            access_key=str(row["access_key"]) if row["access_key"] else None,
            document_number=str(row["document_number"]) if row["document_number"] else None,
            series=str(row["series"]) if row["series"] else None,
            issue_date=date.fromisoformat(row["issue_date"]) if row["issue_date"] else None,
            generated_at=datetime.fromisoformat(row["generated_at"]) if row["generated_at"] else None,
            competence=str(row["competence"]) if row["competence"] else None,
            direction=direction,
            issuer_cnpj=str(row["issuer_cnpj"]) if row["issuer_cnpj"] else None,
            issuer_name=str(row["issuer_name"]) if row["issuer_name"] else None,
            recipient_cnpj=str(row["recipient_cnpj"]) if row["recipient_cnpj"] else None,
            recipient_name=str(row["recipient_name"]) if row["recipient_name"] else None,
            intermediary_cnpj=str(row["intermediary_cnpj"]) if row["intermediary_cnpj"] else None,
            intermediary_name=str(row["intermediary_name"]) if row["intermediary_name"] else None,
            service_value=Decimal(row["service_value"]) if row["service_value"] else None,
            situation=str(row["situation"]) if row["situation"] else None,
            is_cancelled=bool(row["is_cancelled"]),
            xml_cache_path=str(row["xml_cache_path"]) if row["xml_cache_path"] else None,
            official_pdf_cache_path=(
                str(row["official_pdf_cache_path"]) if row["official_pdf_cache_path"] else None
            ),
            xml_sha256=str(row["xml_sha256"]) if row["xml_sha256"] else None,
            pdf_sha256=str(row["pdf_sha256"]) if row["pdf_sha256"] else None,
        )

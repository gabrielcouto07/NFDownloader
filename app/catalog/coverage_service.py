"""Conservative coverage based on consumed batches plus document dates."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone

from app.catalog.models import (
    CatalogCoverage,
    CoverageAssessment,
    CoverageStatus,
)
from app.persistence.database import LocalDatabase


class CoverageService:
    def __init__(self, database: LocalDatabase):
        self.database = database

    def record_sync(
        self,
        company_cnpj: str,
        environment: str,
        *,
        initial_load_completed: bool,
    ) -> CatalogCoverage:
        now = datetime.now(timezone.utc)
        with self.database.connect() as connection:
            document_dates = connection.execute(
                """
                SELECT MIN(issue_date), MAX(issue_date) FROM nfse_document
                WHERE company_cnpj=? AND environment=? AND issue_date IS NOT NULL
                """,
                (company_cnpj, environment),
            ).fetchone()
            batch_stats = connection.execute(
                """
                SELECT MIN(first_nsu), MAX(last_nsu),
                       MIN(requested_nsu),
                       SUM(CASE WHEN status <> 'processed' THEN 1 ELSE 0 END)
                FROM adn_inbox_batch
                WHERE company_cnpj=? AND environment=?
                """,
                (company_cnpj, environment),
            ).fetchone()
            previous = connection.execute(
                """
                SELECT initial_load_completed FROM catalog_coverage
                WHERE company_cnpj=? AND environment=?
                """,
                (company_cnpj, environment),
            ).fetchone()
            completed = initial_load_completed or bool(previous and previous[0])
            first_nsu = batch_stats[0] if batch_stats else None
            last_nsu = batch_stats[1] if batch_stats else None
            began_at_official_start = bool(batch_stats and batch_stats[2] == 0)
            no_pending = bool(batch_stats and int(batch_stats[3] or 0) == 0)
            continuous = began_at_official_start and no_pending
            warnings: list[str] = []
            if not completed:
                warnings.append("Carga inicial ainda não concluída.")
            if not continuous:
                warnings.append("Há lotes pendentes ou o início oficial ainda não foi confirmado.")
            connection.execute(
                """
                INSERT INTO catalog_coverage(
                    company_cnpj, environment, first_contiguous_nsu, last_contiguous_nsu,
                    earliest_document_date, latest_document_date, last_sync_at,
                    initial_load_completed, continuous, warnings, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(company_cnpj, environment) DO UPDATE SET
                    first_contiguous_nsu=excluded.first_contiguous_nsu,
                    last_contiguous_nsu=excluded.last_contiguous_nsu,
                    earliest_document_date=excluded.earliest_document_date,
                    latest_document_date=excluded.latest_document_date,
                    last_sync_at=excluded.last_sync_at,
                    initial_load_completed=excluded.initial_load_completed,
                    continuous=excluded.continuous,
                    warnings=excluded.warnings,
                    updated_at=excluded.updated_at
                """,
                (
                    company_cnpj,
                    environment,
                    first_nsu,
                    last_nsu,
                    document_dates[0] if document_dates else None,
                    document_dates[1] if document_dates else None,
                    now.isoformat(),
                    int(completed),
                    int(continuous),
                    json.dumps(warnings, ensure_ascii=False),
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
        coverage = self.get(company_cnpj, environment)
        assert coverage is not None
        return coverage

    def get(self, company_cnpj: str, environment: str) -> CatalogCoverage | None:
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM catalog_coverage
                WHERE company_cnpj=? AND environment=?
                """,
                (company_cnpj, environment),
            ).fetchone()
        if not row:
            return None
        return CatalogCoverage(
            company_cnpj=str(row["company_cnpj"]),
            environment=str(row["environment"]),
            first_contiguous_nsu=int(row["first_contiguous_nsu"]) if row["first_contiguous_nsu"] is not None else None,
            last_contiguous_nsu=int(row["last_contiguous_nsu"]) if row["last_contiguous_nsu"] is not None else None,
            earliest_document_date=date.fromisoformat(row["earliest_document_date"]) if row["earliest_document_date"] else None,
            latest_document_date=date.fromisoformat(row["latest_document_date"]) if row["latest_document_date"] else None,
            last_sync_at=datetime.fromisoformat(row["last_sync_at"]) if row["last_sync_at"] else None,
            initial_load_completed=bool(row["initial_load_completed"]),
            continuous=bool(row["continuous"]),
            warnings=tuple(json.loads(row["warnings"] or "[]")),
        )

    def assess(
        self,
        company_cnpj: str,
        environment: str,
        date_from: date,
        date_to: date,
    ) -> CoverageAssessment:
        coverage = self.get(company_cnpj, environment)
        if coverage is None or not coverage.last_sync_at:
            return CoverageAssessment(
                CoverageStatus.UNKNOWN,
                "O catálogo local não possui cobertura suficiente para confirmar a ausência de notas.",
                coverage,
            )
        if not coverage.initial_load_completed or not coverage.continuous:
            return CoverageAssessment(
                CoverageStatus.PARTIAL,
                "Parte do período ainda não foi sincronizada.",
                coverage,
            )
        start = coverage.earliest_document_date
        synced_through = coverage.last_sync_at.astimezone().date()
        if start is None:
            return CoverageAssessment(
                CoverageStatus.UNKNOWN,
                "O catálogo local não possui cobertura suficiente para confirmar a ausência de notas.",
                coverage,
            )
        if date_to < start or date_from > synced_through:
            return CoverageAssessment(
                CoverageStatus.OUTSIDE,
                "O período está fora da cobertura atualmente conhecida do catálogo.",
                coverage,
            )
        if date_from >= start and date_to <= synced_through:
            return CoverageAssessment(
                CoverageStatus.FULL,
                "Período totalmente disponível.",
                coverage,
            )
        return CoverageAssessment(
            CoverageStatus.PARTIAL,
            "Parte do período ainda não foi sincronizada.",
            coverage,
        )

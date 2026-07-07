"""Regenerate NFS-e PDFs locally from XML files already saved on disk."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
import hashlib
from pathlib import Path

from sqlalchemy.orm import Session

from app.models import Document
from app.services.nfse_parser import NfseXmlParser, ParsedNfseXml
from app.services.pdf_service import build_fallback_pdf, validate_pdf_file
from app.services.storage_service import StorageService
from app.utils import db_now, logger


@dataclass
class PdfRegenerationSummary:
    """Batch regeneration counters returned by the endpoint."""

    xmls_found: int = 0
    pdfs_valid_kept: int = 0
    pdfs_missing_generated: int = 0
    pdfs_invalid_replaced: int = 0
    pdfs_force_regenerated: int = 0
    pdfs_quarantined: int = 0
    errors: list[str] = field(default_factory=list)
    generated_paths: list[str] = field(default_factory=list)
    quarantined_paths: list[str] = field(default_factory=list)

    @property
    def generated_total(self) -> int:
        return self.pdfs_missing_generated + self.pdfs_invalid_replaced + self.pdfs_force_regenerated


class PdfRegenerationService:
    """Local-only PDF regeneration service. It never calls the API or touches NSU state."""

    def __init__(self, db: Session, storage_service: StorageService | None = None) -> None:
        self.db = db
        self.storage = storage_service or StorageService()
        self.parser = NfseXmlParser()

    def regenerate_pdfs_from_existing_xmls(
        self,
        *,
        query_type: str = "ambos",
        date_from: date | None = None,
        date_to: date | None = None,
        force: bool = False,
        only_invalid: bool = True,
    ) -> PdfRegenerationSummary:
        """Regenerate PDFs from existing XMLs under the NFS-e tree without external calls."""
        summary = PdfRegenerationSummary()
        for xml_path, detected_type in self._iter_xml_files(query_type=query_type):
            try:
                parsed = self.parser.parse_file(xml_path)
                issue_date = parsed.data_emissao or self._date_from_path(xml_path)
                if not self._matches_period(issue_date.date() if issue_date else None, date_from, date_to):
                    continue

                summary.xmls_found += 1
                pdf_path = self._expected_pdf_path(xml_path)
                current_valid = pdf_path.exists() and validate_pdf_file(pdf_path).valid

                if current_valid and not force:
                    summary.pdfs_valid_kept += 1
                    continue
                if current_valid and force and only_invalid:
                    summary.pdfs_valid_kept += 1
                    continue

                replacement_reason = "force" if pdf_path.exists() and current_valid and force else "missing"
                if pdf_path.exists() and not current_valid:
                    replacement_reason = "invalid"
                    quarantined = self.storage.quarantine_pdf(pdf_path, reason="pdf_invalido_regeneracao")
                    if quarantined:
                        summary.pdfs_quarantined += 1
                        summary.quarantined_paths.append(str(quarantined))

                self._write_valid_pdf(xml_path=xml_path, pdf_path=pdf_path, parsed=parsed)
                self._index_pdf(pdf_path=pdf_path, xml_path=xml_path, parsed=parsed, query_type=detected_type, issue_date=issue_date)
                summary.generated_paths.append(str(pdf_path))
                if replacement_reason == "missing":
                    summary.pdfs_missing_generated += 1
                elif replacement_reason == "invalid":
                    summary.pdfs_invalid_replaced += 1
                else:
                    summary.pdfs_force_regenerated += 1
            except Exception as exc:
                message = f"Falha ao regenerar PDF do XML {xml_path}: {exc}"
                logger.error(message, exc_info=True)
                summary.errors.append(message)

        logger.info(
            "Regeneracao de PDFs concluida. xmls=%s validos=%s gerados=%s invalidos_substituidos=%s quarentena=%s erros=%s",
            summary.xmls_found,
            summary.pdfs_valid_kept,
            summary.generated_total,
            summary.pdfs_invalid_replaced,
            summary.pdfs_quarantined,
            len(summary.errors),
        )
        return summary

    def _iter_xml_files(self, *, query_type: str):
        root = self.storage.get_root_path()
        branches: list[tuple[str, str]] = []
        if query_type in {"recebidas", "ambos"}:
            branches.append(("recebidas", "RECEBIDAS"))
        if query_type in {"emitidas", "ambos"}:
            branches.append(("emitidas", "EMITIDAS"))

        for detected_type, branch in branches:
            xml_root = root / branch / "XML"
            if not xml_root.exists():
                continue
            for xml_path in sorted(xml_root.rglob("*.xml")):
                yield xml_path, detected_type

    def _expected_pdf_path(self, xml_path: Path) -> Path:
        parts = list(xml_path.parts)
        replaced = ["PDF" if part == "XML" else part for part in parts]
        return Path(*replaced).with_suffix(".pdf")

    @staticmethod
    def _matches_period(issue_date: date | None, date_from: date | None, date_to: date | None) -> bool:
        if issue_date is None:
            return True
        if date_from and issue_date < date_from:
            return False
        if date_to and issue_date > date_to:
            return False
        return True

    @staticmethod
    def _date_from_path(xml_path: Path) -> datetime | None:
        try:
            year = int(xml_path.parent.parent.name)
            month = int(xml_path.parent.name)
            return datetime(year, month, 1, 9, 0)
        except (ValueError, IndexError):
            return None

    def _write_valid_pdf(self, *, xml_path: Path, pdf_path: Path, parsed: ParsedNfseXml) -> None:
        parsed.xml_path = str(xml_path)
        payload = build_fallback_pdf(data=parsed, nsu=self._nsu_from_xml_path(xml_path))
        content_hash = hashlib.sha256(payload).hexdigest()
        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = pdf_path.with_name(f".{pdf_path.name}.{content_hash[:8]}.tmp")
        logger.info("Regenerando PDF local. xml=%s temporario=%s final=%s", xml_path, temp_path, pdf_path)
        temp_path.write_bytes(payload)
        validation = validate_pdf_file(temp_path)
        if not validation.valid:
            quarantined = self.storage.quarantine_pdf(temp_path, reason=validation.reason or "pdf_temporario_invalido")
            raise ValueError(f"PDF regenerado invalido: {validation.reason}; quarentena={quarantined}")
        temp_path.replace(pdf_path)
        logger.info("PDF regenerado validado. final=%s paginas=%s texto=%s", pdf_path, validation.page_count, validation.text_length)

    def _index_pdf(
        self,
        *,
        pdf_path: Path,
        xml_path: Path,
        parsed: ParsedNfseXml,
        query_type: str,
        issue_date: datetime | None,
    ) -> None:
        existing = self.db.query(Document).filter(Document.file_path == str(pdf_path)).first()
        if existing:
            return
        status = "recebida" if query_type == "recebidas" else "emitida"
        self.db.add(
            Document(
                nsu=self._nsu_from_xml_path(xml_path) or "000000000000000",
                access_key=parsed.codigo_verificacao,
                schema_name="nfse_v1",
                document_type=f"NFS-e {status}",
                document_family="NFSE",
                file_format="PDF",
                issuer_cnpj=parsed.cnpj_prestador,
                issuer_name=parsed.nome_prestador,
                recipient_cnpj=parsed.cnpj_tomador,
                recipient_name=parsed.nome_tomador,
                issue_date=issue_date,
                received_at=db_now(),
                file_path=str(pdf_path),
                file_name=pdf_path.name,
                status=status,
                raw_xml_type="PDF_FALLBACK_REGENERADO",
            )
        )
        self.db.commit()

    @staticmethod
    def _nsu_from_xml_path(xml_path: Path) -> str | None:
        digits = "".join(char for char in xml_path.stem if char.isdigit())
        if not digits:
            return None
        return digits[-15:].zfill(15)

"""Decode every inbox item independently and populate the local catalog."""

from __future__ import annotations

import base64
import binascii
import gzip
import hashlib
import io
import os
import uuid
import zipfile
from pathlib import Path

from app.adn.models import AdnBatchResponse, AdnDocumentItem, AdnDocumentType
from app.catalog.document_repository import DocumentRepository
from app.catalog.inbox_repository import InboxRepository
from app.catalog.models import InboxBatchRecord, ProcessingSummary
from app.nfse.classifier import classify_direction
from app.nfse.parser import NfseXmlParser


MAX_DECOMPRESSED_BYTES = 20 * 1024 * 1024


def decode_document_payload(value: str | None) -> bytes:
    candidate = str(value or "").strip()
    if not candidate:
        raise ValueError("Item sem ArquivoXml.")
    if candidate.lstrip().startswith("<"):
        decoded = candidate.encode("utf-8")
    else:
        try:
            decoded = base64.b64decode(candidate, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("ArquivoXml não contém base64 válido.") from exc
    if decoded.startswith(b"\x1f\x8b"):
        try:
            decoded = gzip.decompress(decoded)
        except (OSError, EOFError) as exc:
            raise ValueError("Falha ao descompactar o GZip do documento.") from exc
    elif decoded.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(decoded)) as archive:
                names = [name for name in archive.namelist() if name.lower().endswith(".xml")]
                if len(names) != 1:
                    raise ValueError("ZIP deve conter exatamente um XML.")
                info = archive.getinfo(names[0])
                if info.file_size > MAX_DECOMPRESSED_BYTES:
                    raise ValueError("XML compactado excede o limite seguro.")
                decoded = archive.read(info)
        except zipfile.BadZipFile as exc:
            raise ValueError("Arquivo ZIP inválido.") from exc
    if len(decoded) > MAX_DECOMPRESSED_BYTES:
        raise ValueError("XML excede o limite seguro.")
    if not decoded.lstrip().startswith(b"<"):
        raise ValueError("O conteúdo decodificado não é XML.")
    return decoded


class BatchProcessor:
    def __init__(
        self,
        documents: DocumentRepository,
        inbox: InboxRepository,
        parser: NfseXmlParser,
        catalog_root: Path,
    ):
        self.documents = documents
        self.inbox = inbox
        self.parser = parser
        self.catalog_root = catalog_root

    def process(
        self,
        *,
        company_cnpj: str,
        environment: str,
        batch: InboxBatchRecord,
        response: AdnBatchResponse,
    ) -> ProcessingSummary:
        self.inbox.mark_processing(batch.id)
        read = cataloged = unsupported = failed = 0
        # Apply events after their base documents. The distribution service may
        # return both in the same batch without guaranteeing presentation order.
        ordered_items = sorted(
            enumerate(response.items),
            key=lambda entry: (
                entry[1].document_type == AdnDocumentType.EVENT,
                entry[0],
            ),
        )
        for _, item in ordered_items:
            read += 1
            try:
                status = self._process_item(
                    company_cnpj=company_cnpj,
                    environment=environment,
                    batch_id=batch.id,
                    item=item,
                )
                if status == "cataloged":
                    cataloged += 1
                else:
                    unsupported += 1
            except Exception as exc:
                failed += 1
                self.inbox.record_item(
                    batch.id,
                    nsu=item.nsu,
                    document_type=item.raw_document_type,
                    access_key=item.access_key,
                    payload_sha256=None,
                    payload_path=None,
                    status="failed",
                    error_code=type(exc).__name__,
                    error_message=str(exc),
                )
        self.inbox.mark_processed(batch.id)
        return ProcessingSummary(read, cataloged, unsupported, failed)

    def _process_item(
        self,
        *,
        company_cnpj: str,
        environment: str,
        batch_id: int,
        item: AdnDocumentItem,
    ) -> str:
        content = decode_document_payload(item.encoded_xml)
        digest = hashlib.sha256(content).hexdigest()
        if item.document_type not in {AdnDocumentType.NFSE, AdnDocumentType.EVENT}:
            path = self._write_cache(
                company_cnpj,
                environment,
                "unsupported",
                f"{digest}.xml",
                content,
            )
            self.inbox.record_item(
                batch_id,
                nsu=item.nsu,
                document_type=item.raw_document_type,
                access_key=item.access_key,
                payload_sha256=digest,
                payload_path=str(path),
                status="unsupported",
            )
            return "unsupported"

        parsed = self.parser.parse(content, event_type=item.event_type)
        access_key = parsed.access_key or item.access_key
        if item.document_type == AdnDocumentType.EVENT:
            updated = bool(
                access_key
                and parsed.is_cancelled
                and self.documents.mark_cancelled(
                    company_cnpj,
                    environment,
                    access_key,
                )
            )
            path = self._write_cache(
                company_cnpj,
                environment,
                "events",
                f"{digest}.xml",
                content,
            )
            self.inbox.record_item(
                batch_id,
                nsu=item.nsu,
                document_type=item.raw_document_type,
                access_key=access_key,
                payload_sha256=digest,
                payload_path=str(path),
                status="event_applied" if updated else "event_stored",
            )
            return "cataloged"

        path = self._write_cache(
            company_cnpj,
            environment,
            "xml",
            f"{digest}.xml",
            content,
        )
        classification = classify_direction(parsed, company_cnpj)
        self.documents.upsert_nfse(
            company_cnpj=company_cnpj,
            environment=environment,
            nsu=item.nsu,
            parsed=parsed,
            classification=classification,
            xml_cache_path=str(path),
            xml_sha256=digest,
        )
        self.inbox.record_item(
            batch_id,
            nsu=item.nsu,
            document_type=item.raw_document_type,
            access_key=access_key,
            payload_sha256=digest,
            payload_path=str(path),
            status="cataloged",
        )
        return "cataloged"

    def _write_cache(
        self,
        company_cnpj: str,
        environment: str,
        category: str,
        name: str,
        content: bytes,
    ) -> Path:
        directory = self.catalog_root / company_cnpj / environment / category
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / name
        if destination.exists():
            return destination
        temporary = directory / f".tmp-{uuid.uuid4().hex[:8]}.part"
        try:
            with temporary.open("xb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        return destination

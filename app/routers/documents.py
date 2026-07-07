"""
API routes for querying and exporting stored documents.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from io import BytesIO
from pathlib import Path
import zipfile

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.responses import StreamingResponse
from sqlalchemy import or_
from sqlalchemy.orm import Query as SqlQuery
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import Document
from app.schemas import DocumentResponse, DocumentsListResponse, PdfRegenerationRequest, PdfRegenerationResponse
from app.services.pdf_regeneration_service import PdfRegenerationService
from app.utils import db_now, logger, parse_date_input

router = APIRouter()


def _apply_document_filters(
    query: SqlQuery,
    *,
    access_key: str | None,
    issuer: str | None,
    issuer_cnpj: str | None,
    recipient: str | None,
    recipient_cnpj: str | None,
    document_family: str | None,
    file_format: str | None,
    status: str | None,
    date_from,
    date_to,
    search_text: str | None,
) -> SqlQuery:
    if access_key:
        query = query.filter(Document.access_key.contains(access_key.strip()))

    issuer_value = (issuer or issuer_cnpj or "").strip()
    if issuer_value:
        query = query.filter(
            or_(
                Document.issuer_cnpj.contains(issuer_value),
                Document.issuer_name.contains(issuer_value),
            )
        )

    recipient_value = (recipient or recipient_cnpj or "").strip()
    if recipient_value:
        query = query.filter(
            or_(
                Document.recipient_cnpj.contains(recipient_value),
                Document.recipient_name.contains(recipient_value),
            )
        )

    if document_family:
        query = query.filter(Document.document_family == document_family.upper())

    if file_format:
        query = query.filter(Document.file_format == file_format.upper())

    if status:
        query = query.filter(Document.status == status.lower())

    if date_from:
        query = query.filter(Document.issue_date >= datetime.combine(date_from, time.min))

    if date_to:
        query = query.filter(Document.issue_date < datetime.combine(date_to + timedelta(days=1), time.min))

    if search_text:
        value = search_text.strip()
        query = query.filter(
            or_(
                Document.access_key.contains(value),
                Document.document_type.contains(value),
                Document.document_family.contains(value.upper()),
                Document.file_name.contains(value),
                Document.file_path.contains(value),
                Document.issuer_cnpj.contains(value),
                Document.issuer_name.contains(value),
                Document.recipient_cnpj.contains(value),
                Document.recipient_name.contains(value),
                Document.status.contains(value.lower()),
            )
        )

    return query


@router.get("", response_model=DocumentsListResponse)
async def list_documents(
    db: Session = Depends(get_db),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=500),
    access_key: str | None = Query(None),
    issuer: str | None = Query(None),
    issuer_cnpj: str | None = Query(None),
    recipient: str | None = Query(None),
    recipient_cnpj: str | None = Query(None),
    document_family: str | None = Query(None),
    file_format: str | None = Query(None),
    status: str | None = Query(None),
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    search_text: str | None = Query(None),
):
    """List indexed documents using SQLite filters."""
    try:
        parsed_date_from = parse_date_input(date_from)
        parsed_date_to = parse_date_input(date_to)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    query = _apply_document_filters(
        db.query(Document),
        access_key=access_key,
        issuer=issuer,
        issuer_cnpj=issuer_cnpj,
        recipient=recipient,
        recipient_cnpj=recipient_cnpj,
        document_family=document_family,
        file_format=file_format,
        status=status,
        date_from=parsed_date_from,
        date_to=parsed_date_to,
        search_text=search_text,
    )

    total = query.count()
    documents = query.order_by(Document.issue_date.desc().nullslast(), Document.created_at.desc()).offset(skip).limit(limit).all()

    return DocumentsListResponse(
        total=total,
        documents=[DocumentResponse.model_validate(doc) for doc in documents],
    )


@router.get("/export")
async def export_documents_zip(
    db: Session = Depends(get_db),
    access_key: str | None = Query(None),
    issuer: str | None = Query(None),
    issuer_cnpj: str | None = Query(None),
    recipient: str | None = Query(None),
    recipient_cnpj: str | None = Query(None),
    document_family: str | None = Query(None),
    file_format: str | None = Query(None),
    status: str | None = Query(None),
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    search_text: str | None = Query(None),
):
    """Export the currently filtered documents into a ZIP file."""
    try:
        parsed_date_from = parse_date_input(date_from)
        parsed_date_to = parse_date_input(date_to)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    query = _apply_document_filters(
        db.query(Document),
        access_key=access_key,
        issuer=issuer,
        issuer_cnpj=issuer_cnpj,
        recipient=recipient,
        recipient_cnpj=recipient_cnpj,
        document_family=document_family,
        file_format=file_format,
        status=status,
        date_from=parsed_date_from,
        date_to=parsed_date_to,
        search_text=search_text,
    )

    documents = query.order_by(Document.created_at.desc()).all()
    if not documents:
        raise HTTPException(status_code=404, detail="Nenhum documento encontrado para exportacao")

    archive = BytesIO()
    with zipfile.ZipFile(archive, mode="w", compression=zipfile.ZIP_DEFLATED) as zip_file:
        for document in documents:
            path = Path(document.file_path)
            if not path.exists():
                logger.warning("Arquivo ignorado na exportacao por nao existir: %s", path)
                continue
            zip_file.write(path, arcname=document.file_name)

    archive.seek(0)
    filename = f"documentos_{db_now():%Y%m%d_%H%M%S}.zip"
    export_dir = settings.get_nfse_root_path() / ".exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    export_path = export_dir / filename
    export_path.write_bytes(archive.getvalue())
    archive.seek(0)

    return StreamingResponse(
        archive,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/regenerate-pdfs", response_model=PdfRegenerationResponse)
async def regenerate_pdfs(
    payload: PdfRegenerationRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> PdfRegenerationResponse:
    """Regenerate PDFs locally from XMLs already saved on disk. No API calls are made."""
    resolved = payload or PdfRegenerationRequest()
    try:
        summary = PdfRegenerationService(db).regenerate_pdfs_from_existing_xmls(
            query_type=resolved.query_type,
            date_from=resolved.date_from,
            date_to=resolved.date_to,
            force=resolved.force,
            only_invalid=resolved.only_invalid,
        )
    except Exception as exc:
        logger.error("Erro na regeneracao local de PDFs: %s", exc, exc_info=True)
        return PdfRegenerationResponse(
            success=False,
            message=f"Erro na regeneracao local de PDFs: {exc}",
            xmls_found=0,
            pdfs_valid_kept=0,
            pdfs_missing_generated=0,
            pdfs_invalid_replaced=0,
            pdfs_force_regenerated=0,
            pdfs_quarantined=0,
            errors=[str(exc)],
        )

    generated_total = summary.generated_total
    return PdfRegenerationResponse(
        success=not summary.errors,
        message=(
            "Regeneracao local concluida usando apenas XMLs ja salvos. "
            f"PDFs gerados/substituidos: {generated_total}; mantidos validos: {summary.pdfs_valid_kept}."
        ),
        xmls_found=summary.xmls_found,
        pdfs_valid_kept=summary.pdfs_valid_kept,
        pdfs_missing_generated=summary.pdfs_missing_generated,
        pdfs_invalid_replaced=summary.pdfs_invalid_replaced,
        pdfs_force_regenerated=summary.pdfs_force_regenerated,
        pdfs_quarantined=summary.pdfs_quarantined,
        errors=summary.errors,
        generated_paths=summary.generated_paths[:20],
        quarantined_paths=summary.quarantined_paths[:20],
    )


@router.get("/{document_id}", response_model=DocumentResponse)
async def get_document(document_id: int, db: Session = Depends(get_db)):
    """Return document metadata."""
    document = db.query(Document).filter(Document.id == document_id).first()
    if not document:
        raise HTTPException(status_code=404, detail="Documento nao encontrado")
    return DocumentResponse.model_validate(document)


@router.get("/{document_id}/download")
async def download_document(document_id: int, db: Session = Depends(get_db)):
    """Download the stored XML or PDF file."""
    document = db.query(Document).filter(Document.id == document_id).first()
    if not document:
        raise HTTPException(status_code=404, detail="Documento nao encontrado")

    file_path = Path(document.file_path)
    if not file_path.exists():
        logger.warning("Arquivo nao encontrado para download: %s", file_path)
        raise HTTPException(status_code=404, detail="Arquivo nao encontrado no servidor")

    media_type = "application/pdf" if document.file_format.upper() == "PDF" else "application/xml"
    logger.info("Download iniciado: %s", file_path)
    return FileResponse(path=file_path, media_type=media_type, filename=document.file_name)

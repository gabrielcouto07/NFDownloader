"""Local validation for files obtained through normal portal actions."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from lxml import etree
from pypdf import PdfReader


@dataclass(frozen=True)
class FileValidation:
    valid: bool
    reason: str
    size_bytes: int


def validate_xml_bytes(content: bytes) -> FileValidation:
    size = len(content)
    if size < 40:
        return FileValidation(False, "Arquivo XML muito pequeno.", size)
    prefix = content[:512].lstrip().lower()
    if prefix.startswith((b"<html", b"<!doctype html")):
        return FileValidation(False, "O arquivo recebido é HTML, não XML fiscal.", size)
    try:
        parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=False)
        root = etree.fromstring(content, parser=parser)
    except (etree.XMLSyntaxError, ValueError) as exc:
        return FileValidation(False, f"XML inválido: {type(exc).__name__}.", size)

    names = {
        etree.QName(element).localname.lower()
        for element in root.iter()
        if isinstance(element.tag, str)
    }
    if not names.intersection({"nfse", "infnfse", "compnfse", "nfses"}):
        return FileValidation(False, "Estrutura fiscal de NFS-e não reconhecida.", size)
    return FileValidation(True, "XML válido.", size)


def validate_xml_file(path: Path) -> FileValidation:
    if not path.is_file():
        return FileValidation(False, "Arquivo XML não encontrado.", 0)
    return validate_xml_bytes(path.read_bytes())


def validate_pdf_bytes(content: bytes) -> FileValidation:
    size = len(content)
    if not content.startswith(b"%PDF"):
        return FileValidation(False, "Cabeçalho PDF ausente.", size)
    if size < 100:
        return FileValidation(False, "Arquivo PDF muito pequeno.", size)
    try:
        reader = PdfReader(BytesIO(content))
        if len(reader.pages) < 1:
            return FileValidation(False, "PDF sem páginas.", size)
    except Exception as exc:
        return FileValidation(False, f"PDF inválido: {type(exc).__name__}.", size)
    return FileValidation(True, "PDF válido.", size)


def validate_pdf_file(path: Path) -> FileValidation:
    if not path.is_file():
        return FileValidation(False, "Arquivo PDF não encontrado.", 0)
    return validate_pdf_bytes(path.read_bytes())

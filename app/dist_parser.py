"""
Parser for SEFAZ DF-e distribution responses.
"""

# TODO: migrate to nfse_client

from __future__ import annotations

import base64
from dataclasses import dataclass
import gzip
from typing import Optional

from lxml import etree

from app.utils import logger


@dataclass
class ParsedDocument:
    """Decoded document extracted from `docZip`."""

    nsu: str
    schema: str
    xml_content: str
    document_family: str
    file_format: str
    status: str
    storage_bucket: str = "XML"
    access_key: Optional[str] = None
    issuer_cnpj: Optional[str] = None
    issuer_name: Optional[str] = None
    recipient_cnpj: Optional[str] = None
    recipient_name: Optional[str] = None
    issue_date: Optional[str] = None
    document_type: Optional[str] = None
    raw_xml_type: Optional[str] = None
    total_value: Optional[str] = None


class DistributionParser:
    """Decode SOAP payloads and extract normalized metadata."""

    @staticmethod
    def parse_response(response_xml: str) -> dict:
        """Parse the full SOAP response and decode each `docZip` item."""
        try:
            root = etree.fromstring(response_xml.encode("utf-8"))
        except Exception as exc:
            logger.error("Erro ao parsear XML de resposta: %s", exc)
            return {
                "cstat": None,
                "xmotivo": None,
                "ultNSU": None,
                "maxNSU": None,
                "documentos": [],
            }

        cstat = DistributionParser._extract_text(root, ".//*[local-name()='cStat']/text()")
        xmotivo = DistributionParser._extract_text(root, ".//*[local-name()='xMotivo']/text()")
        ult_nsu = DistributionParser._extract_text(root, ".//*[local-name()='ultNSU']/text()")
        max_nsu = DistributionParser._extract_text(root, ".//*[local-name()='maxNSU']/text()")

        documents: list[ParsedDocument] = []
        for doc_zip in root.xpath(".//*[local-name()='docZip']"):
            nsu = DistributionParser._get_attribute(doc_zip, "NSU", "nsu")
            schema = DistributionParser._get_attribute(doc_zip, "schema") or "unknown"
            document_family = DistributionParser._get_attribute(doc_zip, "docFamily", "documentFamily") or ""
            file_format = DistributionParser._get_attribute(doc_zip, "fileFormat") or "XML"
            status = DistributionParser._get_attribute(doc_zip, "docStatus", "status") or ""

            if not nsu:
                logger.warning("docZip ignorado por falta de NSU")
                continue

            raw_content = (doc_zip.text or "").strip()
            if not raw_content:
                logger.warning("docZip %s ignorado por falta de conteudo", nsu)
                continue

            try:
                decoded = base64.b64decode(raw_content)
                xml_content = gzip.decompress(decoded).decode("utf-8")
                documents.append(
                    DistributionParser._extract_document_info(
                        nsu=nsu,
                        schema=schema,
                        xml_content=xml_content,
                        document_family=document_family,
                        file_format=file_format,
                        status=status,
                    )
                )
            except Exception as exc:
                logger.error("Erro ao processar docZip %s: %s", nsu, exc)

        return {
            "cstat": cstat,
            "xmotivo": xmotivo,
            "ultNSU": ult_nsu,
            "maxNSU": max_nsu,
            "documentos": documents,
        }

    @staticmethod
    def _extract_document_info(
        nsu: str,
        schema: str,
        xml_content: str,
        document_family: str,
        file_format: str,
        status: str,
    ) -> ParsedDocument:
        try:
            root = etree.fromstring(xml_content.encode("utf-8"))
        except Exception as exc:
            logger.error("Erro ao parsear XML do documento %s: %s", nsu, exc)
            inferred_family = document_family or DistributionParser._infer_document_family(schema, None)
            inferred_status = status or DistributionParser._infer_status_from_schema(schema)
            return ParsedDocument(
                nsu=nsu,
                schema=schema,
                xml_content=xml_content,
                document_family=inferred_family,
                file_format=(file_format or "XML").upper(),
                status=inferred_status,
                storage_bucket=DistributionParser._infer_storage_bucket(schema, inferred_status),
            )

        raw_xml_type = root.tag.split("}")[-1] if "}" in root.tag else root.tag
        resolved_family = document_family or DistributionParser._infer_document_family(schema, raw_xml_type)
        resolved_status = status or DistributionParser._infer_status(root, schema, resolved_family)
        storage_bucket = DistributionParser._infer_storage_bucket(schema, resolved_status)

        return ParsedDocument(
            nsu=nsu,
            schema=schema,
            xml_content=xml_content,
            document_family=resolved_family,
            file_format=(file_format or "XML").upper(),
            status=resolved_status,
            storage_bucket=storage_bucket,
            access_key=DistributionParser._extract_access_key(root),
            issuer_cnpj=DistributionParser._extract_first_text(
                root,
                ".//*[local-name()='emit']/*[local-name()='CNPJ']/text()",
                ".//*[local-name()='prest']/*[local-name()='CNPJ']/text()",
                ".//*[local-name()='emitente']/*[local-name()='CNPJ']/text()",
                ".//*[local-name()='CNPJCPF']/text()",
            ),
            issuer_name=DistributionParser._extract_first_text(
                root,
                ".//*[local-name()='emit']/*[local-name()='xNome']/text()",
                ".//*[local-name()='prest']/*[local-name()='xNome']/text()",
                ".//*[local-name()='emitente']/*[local-name()='xNome']/text()",
                ".//*[local-name()='xNome']/text()",
            ),
            recipient_cnpj=DistributionParser._extract_first_text(
                root,
                ".//*[local-name()='dest']/*[local-name()='CNPJ']/text()",
                ".//*[local-name()='rem']/*[local-name()='CNPJ']/text()",
                ".//*[local-name()='tomador']/*[local-name()='CNPJ']/text()",
                ".//*[local-name()='destinatario']/*[local-name()='CNPJ']/text()",
                ".//*[local-name()='CNPJDest']/text()",
            ),
            recipient_name=DistributionParser._extract_first_text(
                root,
                ".//*[local-name()='dest']/*[local-name()='xNome']/text()",
                ".//*[local-name()='rem']/*[local-name()='xNome']/text()",
                ".//*[local-name()='tomador']/*[local-name()='xNome']/text()",
                ".//*[local-name()='destinatario']/*[local-name()='xNome']/text()",
            ),
            issue_date=DistributionParser._extract_first_text(
                root,
                ".//*[local-name()='dhEmi']/text()",
                ".//*[local-name()='dEmi']/text()",
                ".//*[local-name()='dhEmissao']/text()",
                ".//*[local-name()='dEmissao']/text()",
                ".//*[local-name()='dhEvento']/text()",
                ".//*[local-name()='dhRecbto']/text()",
            ),
            document_type=DistributionParser._infer_document_type(schema, resolved_family, resolved_status),
            raw_xml_type=raw_xml_type,
            total_value=DistributionParser._extract_first_text(
                root,
                ".//*[local-name()='vNF']/text()",
                ".//*[local-name()='vTPrest']/text()",
                ".//*[local-name()='vCarga']/text()",
            ),
        )

    @staticmethod
    def _extract_text(element: etree._Element, xpath: str) -> Optional[str]:
        try:
            result = element.xpath(xpath)
            if not result:
                return None
            value = result[0]
            if isinstance(value, str):
                value = value.strip()
                return value or None
            if hasattr(value, "text") and value.text:
                return value.text.strip()
            return str(value).strip() or None
        except Exception:
            return None

    @staticmethod
    def _extract_first_text(element: etree._Element, *xpaths: str) -> Optional[str]:
        for xpath in xpaths:
            value = DistributionParser._extract_text(element, xpath)
            if value:
                return value
        return None

    @staticmethod
    def _extract_access_key(root: etree._Element) -> Optional[str]:
        for candidate in root.xpath(".//@Id"):
            cleaned = str(candidate).strip()
            if cleaned.startswith("NFe") and len(cleaned) >= 47:
                return cleaned[-44:]
            if cleaned.startswith("CTe") and len(cleaned) >= 47:
                return cleaned[-44:]
            if cleaned.startswith("MDFe") and len(cleaned) >= 48:
                return cleaned[-44:]
            if cleaned.isdigit() and len(cleaned) == 44:
                return cleaned

        for xpath in (
            ".//*[local-name()='chNFe']/text()",
            ".//*[local-name()='chCTe']/text()",
            ".//*[local-name()='chMDFe']/text()",
            ".//*[local-name()='chave']/text()",
        ):
            value = DistributionParser._extract_text(root, xpath)
            if value:
                return value[-44:]

        return None

    @staticmethod
    def _get_attribute(element: etree._Element, *names: str) -> Optional[str]:
        for name in names:
            value = element.get(name)
            if value:
                return value
        return None

    @staticmethod
    def _infer_document_family(schema: str | None, raw_xml_type: str | None) -> str:
        combined = f"{schema or ''} {raw_xml_type or ''}".lower()
        if "nfse" in combined:
            return "NFSE"
        if "mdfe" in combined:
            return "MDFE"
        if "cte" in combined:
            return "CTE"
        return "NFE"

    @staticmethod
    def _infer_document_type(schema: str, document_family: str, status: str) -> str:
        schema_lower = (schema or "").lower()
        if "evento" in schema_lower or status == "evento":
            return "Evento NF-e"

        mapping = {
            "NFE": "NF-e",
            "NFSE": "NFS-e",
            "CTE": "CT-e",
            "MDFE": "MDF-e",
        }
        return mapping.get(document_family.upper(), document_family)

    @staticmethod
    def _infer_status_from_schema(schema: str) -> str:
        schema_lower = (schema or "").lower()
        if "resnfe" in schema_lower:
            return "resumo"
        if "evento" in schema_lower:
            return "evento"
        return "autorizada"

    @staticmethod
    def _infer_status(root: etree._Element, schema: str, document_family: str) -> str:
        schema_lower = (schema or "").lower()

        if "resnfe" in schema_lower:
            return "resumo"
        if "evento" in schema_lower:
            return "evento"

        if document_family == "NFE":
            cstat = DistributionParser._extract_first_text(
                root,
                ".//*[local-name()='protNFe']//*[local-name()='cStat']/text()",
                ".//*[local-name()='cStat']/text()",
            )
            if cstat in {"101", "135", "155"}:
                return "cancelada"
            if cstat == "100":
                return "autorizada"
            return "autorizada"

        if document_family == "NFSE":
            return "emitida"

        return "autorizada"

    @staticmethod
    def _infer_storage_bucket(schema: str, status: str) -> str:
        schema_lower = (schema or "").lower()
        if "evento" in schema_lower or status == "evento":
            return "EVENTOS"
        return "XML"

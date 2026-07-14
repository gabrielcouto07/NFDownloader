"""Bounded parser for current and earlier official NFS-e XML layouts."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Iterable

from lxml import etree

from app.certificate.models import normalize_tax_id
from app.nfse.models import ParsedNfse, Party


class NfseXmlError(ValueError):
    pass


class NfseXmlParser:
    MAX_XML_BYTES = 20 * 1024 * 1024
    RECOGNIZED_ROOTS = {
        "nfse",
        "compnfse",
        "nfses",
        "procnfse",
        "evento",
        "eventonfse",
        "proceventonfse",
        "pedregenvt",
    }

    def parse(self, content: bytes, *, event_type: str | None = None) -> ParsedNfse:
        if not content or len(content) > self.MAX_XML_BYTES:
            raise NfseXmlError("XML ausente ou acima do limite seguro.")
        if content[:512].lstrip().lower().startswith((b"<html", b"<!doctype html")):
            raise NfseXmlError("A resposta contém HTML, não XML fiscal.")
        try:
            parser = etree.XMLParser(
                resolve_entities=False,
                no_network=True,
                recover=False,
                huge_tree=False,
                remove_comments=False,
            )
            root = etree.fromstring(content, parser=parser)
        except (etree.XMLSyntaxError, ValueError) as exc:
            raise NfseXmlError("XML fiscal inválido.") from exc
        root_name = self._local_name(root).casefold()
        names = {self._local_name(element).casefold() for element in root.iter() if isinstance(element.tag, str)}
        if root_name not in self.RECOGNIZED_ROOTS and not names.intersection({"infnfse", "nfse"}):
            raise NfseXmlError("Layout de NFS-e não reconhecido.")

        selected_info = self._first_node(root, ("infNFSe", "InfNfse", "IdentificacaoNfse"))
        info = selected_info if selected_info is not None else root
        official_identifier = self._attribute(info, "Id", "id")
        access_key = self._clean_access_key(
            self._first_text(info, ("chNFSe", "ChaveAcesso", "Chave"))
            or official_identifier
        )
        document_number = self._first_text(info, ("nNFSe", "Numero", "NumeroNfse"))
        series = self._first_text(info, ("serie", "Serie", "SerieNfse"))
        generated_at = self._parse_datetime(
            self._first_text(info, ("dhProc", "DataHoraGeracao", "dhEmi", "DataEmissao"))
        )
        issue_value = self._first_text(info, ("dhEmi", "dEmi", "DataEmissao", "DataGeracao"))
        issue_date = self._parse_date(issue_value) or (generated_at.date() if generated_at else None)
        competence = self._first_text(info, ("dCompet", "Competencia", "DataCompetencia"))

        issuer = self._party(
            root,
            ("emit", "prest", "Prestador", "PrestadorServico", "IdentificacaoPrestador"),
        )
        recipient = self._party(
            root,
            ("toma", "Tomador", "TomadorServico", "IdentificacaoTomador"),
        )
        intermediary = self._party(
            root,
            ("interm", "Intermediario", "IntermediarioServico", "IdentificacaoIntermediario"),
        )
        value = self._parse_decimal(
            self._first_text(
                info,
                ("vServ", "vServPrest", "ValorServicos", "ValorServico", "vLiq"),
            )
        )
        normalized_event = str(event_type or self._first_text(root, ("tpEvento", "TipoEvento")) or "").upper()
        situation = self._first_text(info, ("SitNfse", "Situacao", "Status"))
        cancellation_names = {
            "cancelamento",
            "cancelamentoporsubstituicao",
            "cancelamentoporoficio",
            "cancelamentodeferidoanalisefiscal",
        }
        is_cancelled = "CANCELAMENTO" in normalized_event or bool(names.intersection(cancellation_names))
        if is_cancelled and not situation:
            situation = "CANCELADA"
        municipality = self._first_text(
            info,
            ("xLocEmi", "cLocEmi", "Municipio", "CodigoMunicipio", "xMun"),
        )
        layout_version = (
            self._attribute(root, "versao", "Versao")
            or self._attribute(info, "versao", "Versao")
        )
        return ParsedNfse(
            official_identifier=official_identifier,
            access_key=access_key,
            document_number=document_number,
            series=series,
            generated_at=generated_at,
            issue_date=issue_date,
            competence=competence,
            issuer=issuer,
            recipient=recipient,
            intermediary=intermediary,
            service_value=value,
            situation=situation,
            is_cancelled=is_cancelled,
            municipality=municipality,
            layout_version=layout_version,
            ibs_cbs_present=bool(names.intersection({"ibscbs", "gibscbs", "vibs", "vcbs"})),
            event_type=normalized_event or None,
        )

    def _party(self, root: etree._Element, parent_names: Iterable[str]) -> Party:
        parent = self._first_node(root, parent_names)
        if parent is None:
            return Party()
        tax_id = self._first_text(parent, ("CNPJ", "Cnpj", "CNPJCPF", "CPF"))
        name = self._first_text(
            parent,
            ("xNome", "RazaoSocial", "NomeRazaoSocial", "Nome", "NomeFantasia"),
        )
        return Party(normalize_tax_id(tax_id), name)

    @staticmethod
    def _local_name(element: etree._Element) -> str:
        return etree.QName(element).localname if isinstance(element.tag, str) else ""

    def _first_node(
        self,
        root: etree._Element,
        names: Iterable[str],
    ) -> etree._Element | None:
        expected = {name.casefold() for name in names}
        for element in root.iter():
            if isinstance(element.tag, str) and self._local_name(element).casefold() in expected:
                return element
        return None

    def _first_text(self, root: etree._Element, names: Iterable[str]) -> str | None:
        node = self._first_node(root, names)
        if node is None or node.text is None:
            return None
        value = " ".join(node.text.split()).strip()
        return value or None

    @staticmethod
    def _attribute(element: etree._Element, *names: str) -> str | None:
        for name in names:
            value = element.get(name)
            if value and value.strip():
                return value.strip()
        return None

    @staticmethod
    def _clean_access_key(value: str | None) -> str | None:
        candidate = str(value or "").strip()
        if candidate.upper().startswith("NFS") and len(candidate) > 3:
            candidate = candidate[3:]
        cleaned = "".join(char for char in candidate.upper() if char.isalnum())
        return cleaned or None

    @staticmethod
    def _parse_datetime(value: str | None) -> datetime | None:
        candidate = str(value or "").strip()
        if not candidate:
            return None
        try:
            return datetime.fromisoformat(candidate.replace("Z", "+00:00"))
        except ValueError:
            pass
        for pattern in ("%d/%m/%Y %H:%M:%S", "%d/%m/%y %H:%M:%S", "%d/%m/%Y"):
            try:
                return datetime.strptime(candidate, pattern)
            except ValueError:
                continue
        return None

    @staticmethod
    def _parse_date(value: str | None) -> date | None:
        candidate = str(value or "").strip()
        if not candidate:
            return None
        try:
            return datetime.fromisoformat(candidate.replace("Z", "+00:00")).date()
        except ValueError:
            pass
        for pattern in ("%d/%m/%Y", "%d/%m/%y", "%Y%m%d"):
            try:
                return datetime.strptime(candidate, pattern).date()
            except ValueError:
                continue
        return None

    @staticmethod
    def _parse_decimal(value: str | None) -> Decimal | None:
        candidate = str(value or "").strip().replace(" ", "")
        if not candidate:
            return None
        if "," in candidate and "." in candidate:
            candidate = candidate.replace(".", "").replace(",", ".")
        elif "," in candidate:
            candidate = candidate.replace(",", ".")
        try:
            return Decimal(candidate)
        except InvalidOperation:
            return None

"""Namespace-insensitive parser for NFS-e XML payloads."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path

from lxml import etree

from app.utils import clean_cnpj, logger


@dataclass
class ParsedNfseXml:
    """Normalized fields used by the local DANFSe generator."""

    numero_nfse: str | None = None
    codigo_verificacao: str | None = None
    data_emissao: datetime | None = None
    competencia: str | None = None
    numero_dps: str | None = None
    serie_dps: str | None = None
    regime_tributario: str | None = None
    cnpj_prestador: str | None = None
    nome_prestador: str | None = None
    inscricao_municipal_prestador: str | None = None
    endereco_prestador: str | None = None
    municipio_prestador: str | None = None
    cnpj_tomador: str | None = None
    nome_tomador: str | None = None
    endereco_tomador: str | None = None
    municipio_tomador: str | None = None
    cnpj_intermediario: str | None = None
    nome_intermediario: str | None = None
    valor_servico: str | None = None
    municipio: str | None = None
    discriminacao: str | None = None
    codigo_tributacao_municipal: str | None = None
    municipio_prestacao: str | None = None
    issqn: str | None = None
    aliquota_issqn: str | None = None
    issqn_retido: str | None = None
    irrf: str | None = None
    contribuicoes_federais: str | None = None
    deducoes: str | None = None
    valor_liquido: str | None = None
    tributos_aproximados: str | None = None
    informacoes_complementares: str | None = None
    fin_nfse: str | None = None
    tp_nfse_debito: str | None = None
    tp_nfse_credito: str | None = None
    valor_ajuste_bc: str | None = None
    valor_calc_ajuste_bc_issqn: str | None = None
    valor_calc_ajuste_bc_ibscbs: str | None = None
    layout_version: str | None = None
    qr_code_url: str | None = None
    xml_path: str | None = None


class NfseXmlParser:
    """Parse NFS-e XML using local-name XPath, independent of namespaces."""

    def parse_file(self, xml_path: Path) -> ParsedNfseXml:
        xml_content = xml_path.read_text(encoding="utf-8", errors="replace")
        parsed = self.parse(xml_content)
        parsed.xml_path = str(xml_path)
        return parsed

    def parse(self, xml_content: str) -> ParsedNfseXml:
        root = etree.fromstring(xml_content.encode("utf-8"))
        legacy_deduction = self._first_text(root, "vDedRed")
        legacy_repartition = self._first_text(root, "gReeRepRes/vReeRepRes", "vReeRepRes")
        legacy_calc_issqn = self._first_text(root, "vCalcDR")
        legacy_calc_ibscbs = self._first_text(root, "gReeRepRes/vCalcReeRepRes", "vCalcReeRepRes")
        legacy_layout_detected = any(
            value
            for value in (
                legacy_deduction,
                legacy_repartition,
                legacy_calc_issqn,
                legacy_calc_ibscbs,
            )
        )
        if legacy_layout_detected:
            logger.warning(
                "Layout legado NFSe detectado no XML. Tags antigas de ajuste de base ainda foram recebidas e "
                "serao mapeadas para os campos atuais da Nota Tecnica 009."
            )
        data_emissao_raw = self._first_text(
            root,
            "infNFSe/dhEmi",
            "infNfse/DataEmissao",
            "CompNfse/Nfse/InfNfse/DataEmissao",
            "DPS/infDPS/dhEmi",
            "dhEmi",
            "DataEmissao",
            "dhProc",
        )
        codigo = (
            self._first_text(root, "chNFSe", "chDFe", "CodigoVerificacao", "codigoVerificacao")
            or self._first_attribute(root, "infNFSe", "Id")
            or self._first_attribute(root, "InfNfse", "Id")
        )
        return ParsedNfseXml(
            numero_nfse=self._first_text(root, "nNFSe", "Numero", "NumeroNfse", "nDFSe", "nDPS"),
            codigo_verificacao=codigo,
            data_emissao=self._parse_datetime(data_emissao_raw),
            competencia=self._first_text(root, "dCompet", "Competencia"),
            numero_dps=self._first_text(root, "DPS/infDPS/nDPS", "nDPS", "NumeroDps"),
            serie_dps=self._first_text(root, "DPS/infDPS/serie", "serie", "SerieDps"),
            regime_tributario=self._first_text(
                root,
                "regTrib",
                "RegimeEspecialTributacao",
                "regimeEspecialTributacao",
                "RegimeTributario",
            ),
            cnpj_prestador=self._clean_doc(
                self._first_text(
                    root,
                    "infNFSe/prest/CNPJ",
                    "DPS/infDPS/prest/CNPJ",
                    "Prestador/Cnpj",
                    "PrestadorServico/IdentificacaoPrestador/Cnpj",
                    "PrestadorServico/IdentificacaoPrestador/CpfCnpj/Cnpj",
                    "emit/CNPJ",
                )
            ),
            nome_prestador=self._first_text(
                root,
                "infNFSe/prest/xNome",
                "DPS/infDPS/prest/xNome",
                "Prestador/RazaoSocial",
                "PrestadorServico/RazaoSocial",
                "emit/xNome",
            ),
            inscricao_municipal_prestador=self._first_text(
                root,
                "infNFSe/prest/IM",
                "DPS/infDPS/prest/IM",
                "Prestador/InscricaoMunicipal",
                "PrestadorServico/InscricaoMunicipal",
            ),
            endereco_prestador=self._first_text(
                root,
                "infNFSe/prest/end/NLocComp",
                "Prestador/Endereco/Endereco",
                "PrestadorServico/Endereco/Endereco",
                "emit/enderEmit/xLgr",
            ),
            municipio_prestador=self._first_text(
                root,
                "infNFSe/prest/end/xMun",
                "Prestador/Endereco/Municipio",
                "PrestadorServico/Endereco/Municipio",
                "emit/enderEmit/xMun",
            ),
            cnpj_tomador=self._clean_doc(
                self._first_text(
                    root,
                    "infNFSe/toma/CNPJ",
                    "DPS/infDPS/toma/CNPJ",
                    "Tomador/Cnpj",
                    "TomadorServico/IdentificacaoTomador/CpfCnpj/Cnpj",
                    "toma/CNPJ",
                    "dest/CNPJ",
                )
            ),
            nome_tomador=self._first_text(
                root,
                "infNFSe/toma/xNome",
                "DPS/infDPS/toma/xNome",
                "Tomador/RazaoSocial",
                "TomadorServico/RazaoSocial",
                "toma/xNome",
                "dest/xNome",
            ),
            endereco_tomador=self._first_text(
                root,
                "infNFSe/toma/end/NLocComp",
                "Tomador/Endereco/Endereco",
                "TomadorServico/Endereco/Endereco",
                "dest/enderDest/xLgr",
            ),
            municipio_tomador=self._first_text(
                root,
                "infNFSe/toma/end/xMun",
                "Tomador/Endereco/Municipio",
                "TomadorServico/Endereco/Municipio",
                "dest/enderDest/xMun",
            ),
            cnpj_intermediario=self._clean_doc(
                self._first_text(
                    root,
                    "infNFSe/interm/CNPJ",
                    "DPS/infDPS/interm/CNPJ",
                    "Intermediario/Cnpj",
                    "interm/CNPJ",
                )
            ),
            nome_intermediario=self._first_text(
                root,
                "infNFSe/interm/xNome",
                "DPS/infDPS/interm/xNome",
                "Intermediario/RazaoSocial",
                "interm/xNome",
            ),
            valor_servico=self._first_text(
                root,
                "vServ",
                "ValorServicos",
                "Valores/ValorServicos",
                "Servico/Valores/ValorServicos",
                "valores/vServPrest",
                "vLiq",
            ),
            municipio=self._first_text(
                root,
                "xMun",
                "Servico/MunicipioIncidencia",
                "OrgaoGerador/Municipio",
                "cLocIncid",
                "xLocPrestacao",
            ),
            discriminacao=self._first_text(root, "Discriminacao", "discriminacao", "xDescServ", "DescricaoServico"),
            codigo_tributacao_municipal=self._first_text(
                root,
                "cTribNac",
                "CodigoTributacaoMunicipio",
                "CodigoTributacaoNacional",
                "Servico/CodigoTributacaoMunicipio",
            ),
            municipio_prestacao=self._first_text(
                root,
                "xLocPrestacao",
                "MunicipioPrestacaoServico",
                "MunicipioIncidencia",
                "Servico/MunicipioIncidencia",
            ),
            issqn=self._first_text(root, "vISSQN", "ValorIss", "ValorISS", "Valores/ValorIss"),
            aliquota_issqn=self._first_text(root, "aliq", "Aliquota", "AliquotaIss", "Servico/Valores/Aliquota"),
            issqn_retido=self._first_text(
                root,
                "vISSRet",
                "ValorIssRetido",
                "ValorISSRetido",
                "issRetido",
                "retISSQN",
            ),
            irrf=self._first_text(root, "vIRRF", "ValorIr", "ValorIR", "Valores/ValorIr"),
            contribuicoes_federais=self._first_text(
                root,
                "vRetFed",
                "ValorRetencoesFederais",
                "ValorPis",
                "ValorCofins",
            ),
            deducoes=self._first_text(root, "vDed", "ValorDeducoes", "Valores/ValorDeducoes"),
            valor_liquido=self._first_text(root, "vLiq", "ValorLiquidoNfse", "Valores/ValorLiquidoNfse"),
            tributos_aproximados=self._first_text(
                root,
                "vTotTrib",
                "ValorTributosAproximado",
                "ValorTotalTributos",
            ),
            informacoes_complementares=self._first_text(
                root,
                "infCompl",
                "InformacoesComplementares",
                "OutrasInformacoes",
                "InformacoesAdicionais",
            ),
            fin_nfse=self._first_text(root, "gIBSCBSAjuste/finNFSe", "finNFSe"),
            tp_nfse_debito=self._first_text(root, "gIBSCBSAjuste/tpNFSeDebito", "tpNFSeDebito"),
            tp_nfse_credito=self._first_text(root, "gIBSCBSAjuste/tpNFSeCredito", "tpNFSeCredito"),
            valor_ajuste_bc=(
                self._first_text(root, "vAjusteBC", "gAjusteBC/vAjusteBC", "gIBSCBSAjuste/vAjusteBC")
                or legacy_deduction
                or legacy_repartition
            ),
            valor_calc_ajuste_bc_issqn=(
                self._first_text(root, "vCalcAjusteBCISSQN", "gIBSCBSAjuste/vCalcAjusteBCISSQN")
                or legacy_calc_issqn
            ),
            valor_calc_ajuste_bc_ibscbs=(
                self._first_text(root, "vCalcAjusteBCIBSCBS", "gIBSCBSAjuste/vCalcAjusteBCIBSCBS")
                or legacy_calc_ibscbs
            ),
            layout_version="NT009" if not legacy_layout_detected else "LEGACY_COMPAT",
        )

    @staticmethod
    def _clean_doc(value: str | None) -> str | None:
        cleaned = clean_cnpj(value or "")
        return cleaned or None

    @staticmethod
    def _parse_datetime(value: str | None) -> datetime | None:
        if not value:
            return None
        candidate = value.strip().replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(candidate).replace(tzinfo=None)
        except ValueError:
            pass
        for pattern in ("%Y-%m-%d", "%d/%m/%Y"):
            try:
                return datetime.combine(datetime.strptime(value.strip(), pattern).date(), time(hour=9))
            except ValueError:
                continue
        return None

    @staticmethod
    def _first_attribute(root, tag_name: str, attribute_name: str) -> str | None:
        nodes = root.xpath(f".//*[local-name()='{tag_name}']")
        for node in nodes:
            value = node.get(attribute_name)
            if value:
                return value.strip()
        return None

    def _first_text(self, root, *paths: str) -> str | None:
        for path in paths:
            value = self._text_by_path(root, path)
            if value:
                return value
        return None

    @staticmethod
    def _text_by_path(root, path: str) -> str | None:
        parts = [part for part in path.split("/") if part]
        if not parts:
            return None
        xpath = ".//" + "/".join(f"*[local-name()='{part}']" for part in parts)
        nodes = root.xpath(xpath)
        for node in nodes:
            text = "".join(node.itertext()).strip()
            if text:
                return " ".join(text.split())
        return None

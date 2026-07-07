# LEGACY — NF-e SEFAZ client. Not used in the NFS-e main flow.
# Kept for future reference only.
"""
SEFAZ distribution client with preserved mock mode and real mTLS support.
"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta
import gzip
from typing import Any, Optional

from lxml import etree
import requests
from requests import Response
from requests.exceptions import RequestException, SSLError, Timeout

from app.cert_handler import CertificateHandler, certificate_handler
from app.config import settings
from app.dist_parser import DistributionParser
from app.utils import db_now, logger, now_local


class SefazClient:
    """Client for the NFeDistribuicaoDFe service."""

    ENDPOINTS = {
        "producao": "https://www1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx",
        "homologacao": "https://hom1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx",
    }

    SOAP_ACTION = "http://www.portalfiscal.inf.br/nfe/wsdl/NFeDistribuicaoDFe/nfeDistDFeInteresse"
    SOAP_NAMESPACE = "http://www.portalfiscal.inf.br/nfe/wsdl/NFeDistribuicaoDFe"
    NFE_NAMESPACE = "http://www.portalfiscal.inf.br/nfe"
    LAYOUT_VERSION = "1.01"
    REQUEST_TIMEOUT = 30

    def __init__(
        self,
        config=None,
        cert_handler_instance: CertificateHandler | None = None,
        sefaz_env: str | None = None,
        company_cnpj: str | None = None,
        uf_code: str | None = None,
        use_mock: bool | None = None,
    ):
        self.config = config or settings
        self.sefaz_env = sefaz_env or self.config.sefaz_env
        self.company_cnpj = company_cnpj or self.config.company_cnpj
        self.uf_code = uf_code or self.config.uf_code
        self.use_mock = self.config.use_mock_sefaz if use_mock is None else use_mock
        self.cert_handler = cert_handler_instance or certificate_handler
        self.endpoint = self.ENDPOINTS.get(self.sefaz_env)

        if not self.endpoint:
            logger.warning("Ambiente SEFAZ invalido: %s", self.sefaz_env)

    async def distribuicao_dfe(self, ultimo_nsu: int | str) -> dict[str, Any]:
        """Convenience method that returns a parsed distribution payload."""
        response_xml = await self.query_distribution(str(ultimo_nsu))
        if not response_xml:
            return {
                "cstat": None,
                "xmotivo": "Sem resposta da SEFAZ",
                "ultNSU": None,
                "maxNSU": None,
                "documentos": [],
            }
        return DistributionParser.parse_response(response_xml)

    async def consultar_por_chave(self, chave_acesso: str) -> dict[str, Any]:
        """
        Consulta a SEFAZ diretamente por chave de acesso de 44 digitos.
        Usa o modo consChNFe do NFeDistribuicaoDFe.
        Nao usa NSU. Nao afeta o cursor incremental.
        """
        response_xml = await self.query_access_key(chave_acesso)
        if not response_xml:
            return {
                "cstat": None,
                "xmotivo": "Sem resposta da SEFAZ",
                "ultNSU": None,
                "maxNSU": None,
                "documentos": [],
            }
        return DistributionParser.parse_response(response_xml)

    def build_distribution_request(self, last_nsu: str = "0") -> str:
        """Build the SOAP 1.2 envelope for `nfeDistDFeInteresse`."""
        formatted_nsu = f"{self._parse_nsu(last_nsu):015d}"
        return self._wrap_distribution_payload(
            f"""<distNSU>
            <ultNSU>{formatted_nsu}</ultNSU>
          </distNSU>"""
        )

    def build_access_key_request(self, chave_acesso: str) -> str:
        """Build the SOAP 1.2 envelope for `consChNFe` without any NSU cursor."""
        validated_key = self._validate_access_key(chave_acesso)
        return self._wrap_distribution_payload(
            f"""<consChNFe>
            <chNFe>{validated_key}</chNFe>
          </consChNFe>"""
        )

    def _wrap_distribution_payload(self, body_fragment: str) -> str:
        """Build the common SOAP envelope shared by distNSU and consChNFe."""
        tp_amb = "1" if self.sefaz_env == "producao" else "2"
        return f"""<?xml version="1.0" encoding="utf-8"?>
<soap12:Envelope
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
  xmlns:xsd="http://www.w3.org/2001/XMLSchema"
  xmlns:soap12="http://www.w3.org/2003/05/soap-envelope">
  <soap12:Header>
    <nfeCabecMsg xmlns="{self.SOAP_NAMESPACE}">
      <cUF>{self.uf_code}</cUF>
      <versaoDados>{self.LAYOUT_VERSION}</versaoDados>
    </nfeCabecMsg>
  </soap12:Header>
  <soap12:Body>
      <nfeDistDFeInteresse xmlns="{self.SOAP_NAMESPACE}">
      <nfeDadosMsg>
        <distDFeInt xmlns="{self.NFE_NAMESPACE}" versao="{self.LAYOUT_VERSION}">
          <tpAmb>{tp_amb}</tpAmb>
          <cUFAutor>{self.uf_code}</cUFAutor>
          <CNPJ>{self.company_cnpj}</CNPJ>
          {body_fragment}
        </distDFeInt>
      </nfeDadosMsg>
    </nfeDistDFeInteresse>
  </soap12:Body>
</soap12:Envelope>"""

    async def query_distribution(self, last_nsu: str = "0") -> Optional[str]:
        """Return the raw SOAP XML from mock or the real SEFAZ service."""
        mode = "MOCK" if self.use_mock else "REAL"
        logger.info("Consultando distribuicao DF-e [%s] NSU=%s", mode, last_nsu)

        if self.use_mock:
            return self._get_mock_response(last_nsu)

        self._validate_real_request_context()
        request_xml = self.build_distribution_request(last_nsu)
        return await asyncio.to_thread(self._query_real_sefaz, request_xml)

    async def query_access_key(self, chave_acesso: str) -> Optional[str]:
        """Return the raw SOAP XML from consChNFe without mixing the NSU cursor."""
        validated_key = self._validate_access_key(chave_acesso)
        mode = "MOCK" if self.use_mock else "REAL"
        logger.info("Consultando por chave de acesso: %s [%s]", self._mask_access_key(validated_key), mode)

        if self.use_mock:
            return self._get_mock_access_key_response(validated_key)

        self._validate_real_request_context()
        request_xml = self.build_access_key_request(validated_key)
        return await asyncio.to_thread(self._query_real_sefaz, request_xml)

    def _query_real_sefaz(self, request_xml: str) -> str:
        """Perform a real SOAP request with mutual TLS."""
        headers = {
            "Content-Type": f'application/soap+xml; charset=utf-8; action="{self.SOAP_ACTION}"',
            "SOAPAction": self.SOAP_ACTION,
        }

        logger.info("Enviando requisicao real para %s", self.endpoint)
        if settings.debug:
            logger.debug("SOAP request (primeiros 4000 chars): %s", request_xml[:4000])
        with self.cert_handler.temporary_cert_tuple() as cert_tuple:
            response = self._post_with_retry(request_xml, headers, cert_tuple)
            logger.info("Resposta HTTP recebida: %s", response.status_code)
            if settings.debug:
                logger.debug("Resposta SOAP bruta: %s", response.text[:4000])
            return response.text

    def _post_with_retry(self, request_xml: str, headers: dict[str, str], cert_tuple: tuple[str, str]) -> Response:
        """Submit the request, retrying timeouts once."""
        attempts = 0
        last_error: Optional[Exception] = None

        while attempts < 2:
            attempts += 1
            try:
                response = requests.post(
                    self.endpoint,
                    data=request_xml.encode("utf-8"),
                    headers=headers,
                    cert=cert_tuple,
                    verify=True,
                    timeout=self.REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                return response

            except Timeout as exc:
                last_error = exc
                logger.warning("Timeout ao consultar SEFAZ (tentativa %s/2)", attempts)
                if attempts >= 2:
                    raise RuntimeError("Timeout de rede ao consultar a SEFAZ") from exc

            except SSLError as exc:
                raise RuntimeError(
                    "Falha SSL ao consultar a SEFAZ. Verifique o certificado A1, a cadeia e a validade."
                ) from exc

            except RequestException as exc:
                raise RuntimeError(f"Erro HTTP ao consultar a SEFAZ: {exc}") from exc

        raise RuntimeError(f"Falha ao consultar a SEFAZ: {last_error}")

    def parse_soap_response(self, response_xml: str) -> dict[str, str]:
        """Unwrap the SOAP body for diagnostics."""
        try:
            root = etree.fromstring(response_xml.encode("utf-8"))
            body = root.find(".//{http://www.w3.org/2003/05/soap-envelope}Body")
            if body is None:
                return {"body": response_xml}
            for child in body:
                return {"body": etree.tostring(child, pretty_print=True, encoding="unicode")}
            return {"body": response_xml}
        except Exception as exc:
            logger.error("Erro ao parsear resposta SOAP: %s", exc)
            return {"body": response_xml}

    def _get_mock_response(self, last_nsu: str) -> str:
        """Return a docZip-based SOAP payload for the local mock pipeline."""
        documents = self._build_mock_documents(last_nsu)
        ult_nsu = documents[-1]["nsu"] if documents else last_nsu
        return self._build_mock_distribution_response(
            documents=documents,
            cstat="138",
            xmotivo="Documentos mock gerados com sucesso",
            ult_nsu=ult_nsu,
            max_nsu=ult_nsu,
        )

    def _get_mock_access_key_response(self, chave_acesso: str) -> str:
        """Return a consChNFe-style mock response without any incremental NSU dependency."""
        documents = [document for document in self._build_mock_documents("0") if document["access_key"] == chave_acesso]
        if not documents:
            return self._build_mock_distribution_response(
                documents=[],
                cstat="137",
                xmotivo="Nenhum documento localizado para a chave informada",
                ult_nsu="000000000000000",
                max_nsu="000000000000000",
            )

        return self._build_mock_distribution_response(
            documents=documents,
            cstat="138",
            xmotivo="Documento localizado por chave de acesso",
            ult_nsu="000000000000000",
            max_nsu="000000000000000",
        )

    def _build_mock_distribution_response(
        self,
        *,
        documents: list[dict[str, str]],
        cstat: str,
        xmotivo: str,
        ult_nsu: str,
        max_nsu: str,
    ) -> str:
        """Render a generic mock SOAP response for both distNSU and consChNFe."""
        body = "\n".join(
            self._render_doc_zip(
                nsu=document["nsu"],
                schema=document["schema"],
                document_family=document["document_family"],
                file_format=document["file_format"],
                status=document["status"],
                xml_content=document["xml_content"],
            )
            for document in documents
        )

        return f"""<?xml version="1.0" encoding="UTF-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"
               xmlns:dist="http://www.portalfiscal.inf.br/webservices/NFeDistribuicaoDFe">
    <soap:Body>
        <dist:nfeDistDFeInteresseResponse>
            <dist:nfeDistDFeInteresseResult>
                <dist:retDistDFeInt versao="1.01">
                    <dist:tpAmb>{"1" if self.sefaz_env == "producao" else "2"}</dist:tpAmb>
                    <dist:verAplic>MOCK-LOCAL</dist:verAplic>
                    <dist:cStat>{cstat}</dist:cStat>
                    <dist:xMotivo>{xmotivo}</dist:xMotivo>
                    <dist:dhResp>{now_local().replace(microsecond=0).isoformat()}</dist:dhResp>
                    <dist:ultNSU>{ult_nsu}</dist:ultNSU>
                    <dist:maxNSU>{max_nsu}</dist:maxNSU>
                    {body}
                </dist:retDistDFeInt>
            </dist:nfeDistDFeInteresseResult>
        </dist:nfeDistDFeInteresseResponse>
    </soap:Body>
</soap:Envelope>"""

    def _build_mock_documents(self, last_nsu: str) -> list[dict[str, str]]:
        """Generate a consistent set of local XML documents."""
        base_nsu = self._parse_nsu(last_nsu)
        company_cnpj = self.company_cnpj if self.company_cnpj.isdigit() and len(self.company_cnpj) == 14 else "12345678000195"
        now = db_now().replace(microsecond=0)

        def next_nsu(offset: int) -> str:
            return f"{base_nsu + offset:015d}"

        nfe_key = self._build_access_key(base_nsu + 1, now, "11222333000181")
        nfe_cancel_key = self._build_access_key(base_nsu + 2, now - timedelta(days=1), "99888777000166")
        nfse_key = self._build_access_key(base_nsu + 3, now - timedelta(days=2), "44556677000155")
        cte_key = self._build_access_key(base_nsu + 4, now - timedelta(days=3), "22334455000199")
        mdfe_key = self._build_access_key(base_nsu + 5, now - timedelta(days=4), "66778899000144")

        return [
            {
                "nsu": next_nsu(1),
                "schema": "procNFe_v4.00",
                "document_family": "NFE",
                "file_format": "XML",
                "status": "autorizada",
                "access_key": nfe_key,
                "xml_content": self._mock_nfe_xml(
                    access_key=nfe_key,
                    issued_at=now,
                    issuer_cnpj="11222333000181",
                    issuer_name="Fornecedor Mock Alpha",
                    recipient_cnpj=company_cnpj,
                    recipient_name=settings.app_name,
                    note_number=4001,
                    cstat="100",
                    xmotivo="Autorizado o uso da NF-e",
                ),
            },
            {
                "nsu": next_nsu(2),
                "schema": "procNFe_v4.00",
                "document_family": "NFE",
                "file_format": "XML",
                "status": "cancelada",
                "access_key": nfe_cancel_key,
                "xml_content": self._mock_nfe_xml(
                    access_key=nfe_cancel_key,
                    issued_at=now - timedelta(days=1),
                    issuer_cnpj="99888777000166",
                    issuer_name="Distribuidora Mock Beta",
                    recipient_cnpj=company_cnpj,
                    recipient_name=settings.app_name,
                    note_number=4002,
                    cstat="101",
                    xmotivo="Cancelamento homologado",
                ),
            },
            {
                "nsu": next_nsu(3),
                "schema": "procNFSe_v1.00",
                "document_family": "NFSE",
                "file_format": "XML",
                "status": "emitida",
                "access_key": nfse_key,
                "xml_content": self._mock_nfse_xml(
                    access_key=nfse_key,
                    issued_at=now - timedelta(days=2),
                    issuer_cnpj="44556677000155",
                    issuer_name="Servico Mock Consultoria",
                    recipient_cnpj=company_cnpj,
                    recipient_name=settings.app_name,
                    invoice_number="83015",
                ),
            },
            {
                "nsu": next_nsu(4),
                "schema": "procCTe_v4.00",
                "document_family": "CTE",
                "file_format": "XML",
                "status": "autorizada",
                "access_key": cte_key,
                "xml_content": self._mock_cte_xml(
                    access_key=cte_key,
                    issued_at=now - timedelta(days=3),
                    issuer_cnpj="22334455000199",
                    issuer_name="Transportadora Mock Sul",
                    recipient_cnpj=company_cnpj,
                    recipient_name=settings.app_name,
                    cte_number="120045",
                ),
            },
            {
                "nsu": next_nsu(5),
                "schema": "procMDFe_v3.00",
                "document_family": "MDFE",
                "file_format": "XML",
                "status": "autorizada",
                "access_key": mdfe_key,
                "xml_content": self._mock_mdfe_xml(
                    access_key=mdfe_key,
                    issued_at=now - timedelta(days=4),
                    issuer_cnpj="66778899000144",
                    issuer_name="Logistica Mock Norte",
                    recipient_cnpj=company_cnpj,
                    recipient_name=settings.app_name,
                    mdfe_number="990012",
                ),
            },
        ]

    @staticmethod
    def _render_doc_zip(
        nsu: str,
        schema: str,
        document_family: str,
        file_format: str,
        status: str,
        xml_content: str,
    ) -> str:
        packed = gzip.compress(xml_content.encode("utf-8"))
        encoded = base64.b64encode(packed).decode("ascii")
        return (
            f'<dist:docZip NSU="{nsu}" schema="{schema}" '
            f'docFamily="{document_family}" fileFormat="{file_format}" docStatus="{status}">{encoded}</dist:docZip>'
        )

    @staticmethod
    def _parse_nsu(value: str | None) -> int:
        try:
            return int(value or "0")
        except (TypeError, ValueError):
            return 0

    def _validate_real_request_context(self) -> None:
        """Validate endpoint, CNPJ and UF before a real SOAP request."""
        if not self.endpoint:
            raise RuntimeError("Endpoint SEFAZ nao configurado")

        if not self.company_cnpj or len(self.company_cnpj) != 14 or not self.company_cnpj.isdigit():
            raise RuntimeError("CNPJ invalido ou nao configurado")

        if not self.uf_code or len(self.uf_code) != 2 or not self.uf_code.isdigit():
            raise RuntimeError("UF_CODE invalido ou nao configurado")

    @staticmethod
    def _validate_access_key(chave_acesso: str) -> str:
        """Ensure the access key is exactly 44 numeric digits."""
        candidate = str(chave_acesso or "").strip()
        if len(candidate) != 44 or not candidate.isdigit():
            raise RuntimeError("Chave de acesso invalida. Informe exatamente 44 digitos numericos.")
        return candidate

    @staticmethod
    def _mask_access_key(chave_acesso: str) -> str:
        """Return a short masked representation for logs."""
        return f"{chave_acesso[:4]}...{chave_acesso[-4:]}"

    @staticmethod
    def _build_access_key(sequence: int, issued_at: datetime, issuer_cnpj: str) -> str:
        tail = f"{sequence:024d}"
        return f"35{issued_at:%y%m}{issuer_cnpj}{tail}"

    @staticmethod
    def _mock_nfe_xml(
        access_key: str,
        issued_at: datetime,
        issuer_cnpj: str,
        issuer_name: str,
        recipient_cnpj: str,
        recipient_name: str,
        note_number: int,
        cstat: str,
        xmotivo: str,
    ) -> str:
        total_value = 275.9 + (note_number / 10)
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00">
  <NFe>
    <infNFe Id="NFe{access_key}">
      <ide>
        <cUF>35</cUF>
        <natOp>Compra para revenda</natOp>
        <mod>55</mod>
        <serie>1</serie>
        <nNF>{note_number}</nNF>
        <dhEmi>{issued_at.isoformat()}</dhEmi>
      </ide>
      <emit>
        <CNPJ>{issuer_cnpj}</CNPJ>
        <xNome>{issuer_name}</xNome>
      </emit>
      <dest>
        <CNPJ>{recipient_cnpj}</CNPJ>
        <xNome>{recipient_name}</xNome>
      </dest>
      <total>
        <ICMSTot>
          <vNF>{total_value:.2f}</vNF>
        </ICMSTot>
      </total>
    </infNFe>
  </NFe>
  <protNFe>
    <infProt>
      <cStat>{cstat}</cStat>
      <xMotivo>{xmotivo}</xMotivo>
    </infProt>
  </protNFe>
</nfeProc>"""

    @staticmethod
    def _mock_nfse_xml(
        access_key: str,
        issued_at: datetime,
        issuer_cnpj: str,
        issuer_name: str,
        recipient_cnpj: str,
        recipient_name: str,
        invoice_number: str,
    ) -> str:
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<nfseProc>
  <Nfse>
    <InfNfse Id="NFSE{access_key}">
      <Numero>{invoice_number}</Numero>
      <DataEmissao>{issued_at.isoformat()}</DataEmissao>
      <emitente>
        <CNPJ>{issuer_cnpj}</CNPJ>
        <xNome>{issuer_name}</xNome>
      </emitente>
      <destinatario>
        <CNPJ>{recipient_cnpj}</CNPJ>
        <xNome>{recipient_name}</xNome>
      </destinatario>
    </InfNfse>
  </Nfse>
</nfseProc>"""

    @staticmethod
    def _mock_cte_xml(
        access_key: str,
        issued_at: datetime,
        issuer_cnpj: str,
        issuer_name: str,
        recipient_cnpj: str,
        recipient_name: str,
        cte_number: str,
    ) -> str:
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<cteProc xmlns="http://www.portalfiscal.inf.br/cte" versao="4.00">
  <CTe>
    <infCte Id="CTe{access_key}">
      <ide>
        <nCT>{cte_number}</nCT>
        <dhEmi>{issued_at.isoformat()}</dhEmi>
      </ide>
      <emit>
        <CNPJ>{issuer_cnpj}</CNPJ>
        <xNome>{issuer_name}</xNome>
      </emit>
      <rem>
        <CNPJ>{recipient_cnpj}</CNPJ>
        <xNome>{recipient_name}</xNome>
      </rem>
    </infCte>
  </CTe>
</cteProc>"""

    @staticmethod
    def _mock_mdfe_xml(
        access_key: str,
        issued_at: datetime,
        issuer_cnpj: str,
        issuer_name: str,
        recipient_cnpj: str,
        recipient_name: str,
        mdfe_number: str,
    ) -> str:
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<mdfeProc xmlns="http://www.portalfiscal.inf.br/mdfe" versao="3.00">
  <MDFe>
    <infMDFe Id="MDFe{access_key}">
      <ide>
        <nMDF>{mdfe_number}</nMDF>
        <dhEmi>{issued_at.isoformat()}</dhEmi>
      </ide>
      <emit>
        <CNPJ>{issuer_cnpj}</CNPJ>
        <xNome>{issuer_name}</xNome>
      </emit>
      <destinatario>
        <CNPJ>{recipient_cnpj}</CNPJ>
        <xNome>{recipient_name}</xNome>
      </destinatario>
    </infMDFe>
  </MDFe>
</mdfeProc>"""


sefaz_client = SefazClient()

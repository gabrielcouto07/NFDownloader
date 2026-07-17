import base64
import gzip
from datetime import date
from decimal import Decimal

import pytest

from app.catalog.processor import decode_document_payload
from app.nfse.classifier import classify_direction
from app.nfse.models import DocumentDirection
from app.nfse.parser import NfseXmlError, NfseXmlParser


XML = """<?xml version="1.0" encoding="UTF-8"?>
<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse" versao="1.01">
  <infNFSe Id="NFSABC123">
    <nNFSe>123</nNFSe><serie>90000</serie>
    <dhEmi>2026-07-13T10:30:00-03:00</dhEmi><dCompet>2026-07-01</dCompet>
    <emit><CNPJ>11222333000144</CNPJ><xNome>Prestador</xNome></emit>
    <toma><CNPJ>00902087300013</CNPJ><xNome>Tomador</xNome></toma>
    <interm><CNPJ>99888777000166</CNPJ><xNome>Intermediário</xNome></interm>
    <valores><vServ>1.234,56</vServ></valores>
    <IBSCBS><vIBS>10.00</vIBS><vCBS>2.00</vCBS></IBSCBS>
  </infNFSe>
</NFSe>""".encode("utf-8")


def test_decodes_base64_gzip_and_parses_current_layout() -> None:
    encoded = base64.b64encode(gzip.compress(XML)).decode()
    parsed = NfseXmlParser().parse(decode_document_payload(encoded))

    assert parsed.access_key == "ABC123"
    assert parsed.document_number == "123"
    assert parsed.series == "90000"
    assert parsed.issue_date == date(2026, 7, 13)
    assert parsed.competence == "2026-07-01"
    assert parsed.issuer.cnpj == "11222333000144"
    assert parsed.recipient.cnpj == "00902087300013"
    assert parsed.intermediary.cnpj == "99888777000166"
    assert parsed.service_value == Decimal("1234.56")
    assert parsed.layout_version == "1.01"
    assert parsed.ibs_cbs_present is True


def test_parses_legacy_names_and_two_digit_date() -> None:
    content = b"""<CompNfse Versao="2"><Nfse><IdentificacaoNfse id="OLD">
      <Numero>8</Numero><DataEmissao>13/07/26</DataEmissao>
      <Prestador><Cnpj>11222333000144</Cnpj><RazaoSocial>P</RazaoSocial></Prestador>
      <Tomador><Cnpj>00902087300013</Cnpj><RazaoSocial>T</RazaoSocial></Tomador>
      <ValorServicos>10,25</ValorServicos></IdentificacaoNfse></Nfse></CompNfse>"""

    parsed = NfseXmlParser().parse(content)

    assert parsed.issue_date == date(2026, 7, 13)
    assert parsed.service_value == Decimal("10.25")


def test_cancel_event_is_detected() -> None:
    event = b"<EventoNfse><infNFSe Id='NFSKEY'><chNFSe>KEY</chNFSe><tpEvento>CANCELAMENTO</tpEvento></infNFSe></EventoNfse>"

    parsed = NfseXmlParser().parse(event, event_type="CANCELAMENTO_POR_OFICIO")

    assert parsed.is_cancelled is True
    assert parsed.situation == "CANCELADA"


def test_parses_official_evento_envelope_received_from_adn() -> None:
    event = b"""<evento versao="1.00"><infEvento Id="EVT1">
      <pedRegEvento><infPedReg><chNFSe>KEY1</chNFSe>
      <e101101><xDesc>Cancelamento</xDesc></e101101>
      </infPedReg></pedRegEvento></infEvento></evento>"""

    parsed = NfseXmlParser().parse(event, event_type="CANCELAMENTO")

    assert parsed.access_key == "KEY1"
    assert parsed.is_cancelled is True
    assert parsed.situation == "CANCELADA"


@pytest.mark.parametrize("content", [b"<html>login</html>", b"<root/>", b"<NFSe>"])
def test_rejects_html_unknown_and_invalid_xml(content: bytes) -> None:
    with pytest.raises(NfseXmlError):
        NfseXmlParser().parse(content)


def test_classifies_received_issued_undefined_and_multiple_roles() -> None:
    parser = NfseXmlParser()
    received = parser.parse(XML)
    assert classify_direction(received, "00902087300013").direction == DocumentDirection.RECEIVED
    assert classify_direction(received, "11222333000144").direction == DocumentDirection.ISSUED
    assert classify_direction(received, "77777777000177").direction == DocumentDirection.UNDEFINED
    multi_xml = XML.replace(b"99888777000166", b"00902087300013")
    multi = classify_direction(parser.parse(multi_xml), "00902087300013")
    assert multi.direction == DocumentDirection.RECEIVED
    assert "multiplos_papeis" in multi.reason

import json
from datetime import datetime, timezone

import pytest

from app.adn.client import AdnDistributionClient
from app.adn.config import AdnClientConfig, AdnEnvironment
from app.adn.exceptions import (
    AdnAuthenticationError,
    AdnConfigurationError,
    AdnRateLimitError,
    AdnRejectionError,
    AdnTimeoutError,
    AdnUnexpectedResponseError,
)
from app.adn.models import AdnDocumentType, ProcessingStatus
from app.certificate.windows_store import CertificateHttpResponse


def payload(*, status="DOCUMENTOS_LOCALIZADOS", items=None, errors=None) -> bytes:
    return json.dumps(
        {
            "StatusProcessamento": status,
            "LoteDFe": items if items is not None else [],
            "Alertas": [],
            "Erros": errors or [],
            "TipoAmbiente": "HOMOLOGACAO",
            "VersaoAplicativo": "1.0",
            "DataHoraProcessamento": "2026-07-14T10:00:00-03:00",
        }
    ).encode()


class Transport:
    def __init__(self, response=None, error=None):
        self.response = response or CertificateHttpResponse(200, {}, payload())
        self.error = error
        self.urls = []

    def get(self, url, *, headers=None, timeout_seconds=30):
        self.urls.append(url)
        if self.error:
            raise self.error
        return self.response


def client(transport: Transport) -> AdnDistributionClient:
    return AdnDistributionClient(AdnClientConfig.for_environment("homologacao"), transport)


def test_builds_official_endpoint_parameters_and_parses_batch() -> None:
    transport = Transport(
        CertificateHttpResponse(
            200,
            {"content-type": "application/json"},
            payload(
                items=[
                    {
                        "NSU": 17,
                        "ChaveAcesso": "ABC",
                        "TipoDocumento": "NFSE",
                        "ArquivoXml": "eA==",
                        "DataHoraGeracao": "2026-07-13T12:00:00Z",
                    }
                ]
            ),
        )
    )

    result = client(transport).fetch_batch(17, company_cnpj="00.902.087/3000-13")

    assert transport.urls == [
        "https://adn.producaorestrita.nfse.gov.br/contribuintes/DFe/17?lote=true&cnpjConsulta=00902087300013"
    ]
    assert result.processing_status == ProcessingStatus.DOCUMENTS_FOUND
    assert result.items[0].document_type == AdnDocumentType.NFSE
    assert result.first_nsu == result.last_nsu == 17
    assert result.next_nsu == 18


def test_parses_empty_lot_without_inventing_next_cursor() -> None:
    transport = Transport(
        CertificateHttpResponse(
            200,
            {},
            payload(status="NENHUM_DOCUMENTO_LOCALIZADO"),
        )
    )

    result = client(transport).fetch_batch(21)

    assert result.items == ()
    assert result.next_nsu == 21


def test_e2220_with_no_documents_is_a_normal_terminal_response() -> None:
    transport = Transport(
        CertificateHttpResponse(
            400,
            {},
            payload(
                status="NENHUM_DOCUMENTO_LOCALIZADO",
                errors=[
                    {
                        "Codigo": "E2220",
                        "Descricao": "Nenhum documento localizado.",
                    }
                ],
            ),
        )
    )

    result = client(transport).fetch_batch(21)

    assert result.processing_status == ProcessingStatus.NO_DOCUMENTS
    assert result.items == ()
    assert result.next_nsu == 21


@pytest.mark.parametrize("status", [401, 403, 496])
def test_authentication_statuses_are_typed(status: int) -> None:
    with pytest.raises(AdnAuthenticationError):
        client(Transport(CertificateHttpResponse(status, {}, b""))).fetch_batch(0)


def test_429_uses_retry_after_and_never_retries() -> None:
    transport = Transport(CertificateHttpResponse(429, {"retry-after": "120"}, b""))

    with pytest.raises(AdnRateLimitError) as captured:
        client(transport).fetch_batch(0)

    assert captured.value.retry_after_seconds == 120
    assert len(transport.urls) == 1
    assert captured.value.blocked_until > datetime.now(timezone.utc)


def test_timeout_invalid_json_and_rejection_are_typed() -> None:
    with pytest.raises(AdnTimeoutError):
        client(Transport(error=TimeoutError())).fetch_batch(0)
    with pytest.raises(AdnUnexpectedResponseError):
        client(Transport(CertificateHttpResponse(200, {}, b"<html>"))).fetch_batch(0)
    rejection = payload(
        status="REJEICAO",
        errors=[{"Codigo": "E001", "Descricao": "Consulta rejeitada"}],
    )
    with pytest.raises(AdnRejectionError) as captured:
        client(Transport(CertificateHttpResponse(400, {}, rejection))).fetch_batch(0)
    assert captured.value.codes == ("E001",)
    assert captured.value.raw_payload == rejection


def test_external_domain_configuration_is_blocked() -> None:
    bad = AdnClientConfig(
        AdnEnvironment.HOMOLOGATION,
        "https://example.com/contribuintes",
        "https://example.com/danfse",
    )
    with pytest.raises(AdnConfigurationError):
        AdnDistributionClient(bad, Transport())

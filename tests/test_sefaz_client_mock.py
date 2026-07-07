"""
Tests for the preserved mock SEFAZ client flow.
"""

import pytest
from fastapi.testclient import TestClient

from app.dist_parser import DistributionParser
from app.legacy.sefaz_client import SefazClient
from app.main import app


@pytest.mark.asyncio
async def test_mock_client_returns_valid_distribution_payload():
    client = SefazClient(use_mock=True)
    response_xml = await client.query_distribution("0")

    assert response_xml is not None
    parsed = DistributionParser.parse_response(response_xml)
    assert parsed["cstat"] == "138"
    assert len(parsed["documentos"]) >= 5
    assert parsed["documentos"][0].access_key is not None


@pytest.mark.asyncio
async def test_mock_client_consultar_por_chave_returns_single_document():
    client = SefazClient(use_mock=True)
    distribution_xml = await client.query_distribution("0")
    parsed_distribution = DistributionParser.parse_response(distribution_xml)
    access_key = parsed_distribution["documentos"][0].access_key

    parsed = await client.consultar_por_chave(access_key)

    assert parsed["cstat"] == "138"
    assert len(parsed["documentos"]) == 1
    assert parsed["documentos"][0].access_key == access_key


@pytest.mark.asyncio
async def test_consultar_por_chave_builds_request_without_ult_nsu(monkeypatch):
    access_key = "35260612345678000195000000000000000000000001"
    captured_request = {}
    client = SefazClient(
        use_mock=False,
        sefaz_env="producao",
        company_cnpj="12345678000195",
        uf_code="31",
    )

    def fake_query_real_sefaz(request_xml: str) -> str:
        captured_request["xml"] = request_xml
        return client._get_mock_access_key_response(access_key)

    monkeypatch.setattr(client, "_query_real_sefaz", fake_query_real_sefaz)

    response_xml = await client.query_access_key(access_key)

    assert response_xml is not None
    assert "<consChNFe>" in captured_request["xml"]
    assert f"<chNFe>{access_key}</chNFe>" in captured_request["xml"]
    assert "<ultNSU>" not in captured_request["xml"]
    assert "<distNSU>" not in captured_request["xml"]


def test_mock_sync_still_saves_files():
    with TestClient(app) as client:
        response = client.post("/sync/manual")
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["documents_saved"] >= 3
        assert data["storage_path"]


def test_sefaz_client_uses_correct_endpoint_and_tp_amb_for_each_environment():
    homolog_client = SefazClient(
        use_mock=False,
        sefaz_env="homologacao",
        company_cnpj="12345678000195",
        uf_code="31",
    )
    producao_client = SefazClient(
        use_mock=False,
        sefaz_env="producao",
        company_cnpj="12345678000195",
        uf_code="31",
    )

    assert homolog_client.endpoint == SefazClient.ENDPOINTS["homologacao"]
    assert "<tpAmb>2</tpAmb>" in homolog_client.build_distribution_request("0")
    assert producao_client.endpoint == SefazClient.ENDPOINTS["producao"]
    assert "<tpAmb>1</tpAmb>" in producao_client.build_distribution_request("0")
    assert "<consChNFe>" in producao_client.build_access_key_request("35260612345678000195000000000000000000000001")

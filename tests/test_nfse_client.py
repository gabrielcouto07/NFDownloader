"""Focused tests for the production safeguards in the NFS-e client."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta

import pytest

from app.clients.nfse_client import NfseClient, NfseClientError, NfseFetchResult, NfseRateLimitError, NfseRemoteDocument
from app.config import settings
from app.utils import db_now


class _DummyResponse:
    def __init__(self, *, status_code: int, headers: dict[str, str] | None = None, payload=None):
        self.status_code = status_code
        self.headers = headers or {}
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


class _SequencedSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    def get(self, *args, **kwargs):
        self.calls += 1
        return self._responses.pop(0)


class _PdfResponse:
    def __init__(self, *, status_code: int, content: bytes, content_type: str):
        self.status_code = status_code
        self.content = content
        self.headers = {"content-type": content_type}


@contextmanager
def _dummy_cert_tuple():
    yield ("cert.pem", "key.pem")


@pytest.fixture
def original_nfse_settings():
    snapshot = {
        "nfse_rate_limit_default_seconds": settings.nfse_rate_limit_default_seconds,
        "nfse_rate_limit_max_auto_retry_seconds": settings.nfse_rate_limit_max_auto_retry_seconds,
        "nfse_base_nsu": settings.nfse_base_nsu,
        "nfse_real_start_nsu": settings.nfse_real_start_nsu,
        "nfse_danfse_api_deprecated": settings.nfse_danfse_api_deprecated,
    }
    yield
    settings.nfse_rate_limit_default_seconds = snapshot["nfse_rate_limit_default_seconds"]
    settings.nfse_rate_limit_max_auto_retry_seconds = snapshot["nfse_rate_limit_max_auto_retry_seconds"]
    settings.nfse_base_nsu = snapshot["nfse_base_nsu"]
    settings.nfse_real_start_nsu = snapshot["nfse_real_start_nsu"]
    settings.nfse_danfse_api_deprecated = snapshot["nfse_danfse_api_deprecated"]


def test_rate_limit_uses_retry_after_header(monkeypatch, original_nfse_settings):
    settings.nfse_rate_limit_default_seconds = 300
    settings.nfse_rate_limit_max_auto_retry_seconds = 0
    client = NfseClient(use_mock=False)
    session = _SequencedSession([_DummyResponse(status_code=429, headers={"Retry-After": "120"})])
    monkeypatch.setattr("app.clients.nfse_client.NfseClient._ensure_cert_tuple_ready", lambda *args, **kwargs: None)

    with pytest.raises(NfseRateLimitError) as exc_info:
        client._request_distribution_batch(session, ("cert.pem", "key.pem"), 15)

    error = exc_info.value
    assert error.retry_after_header == "120"
    assert error.retry_after_seconds == 120
    assert error.blocked_until >= db_now() + timedelta(seconds=119)
    assert session.calls == 1


def test_rate_limit_uses_fallback_when_retry_after_is_missing(monkeypatch, original_nfse_settings):
    settings.nfse_rate_limit_default_seconds = 420
    settings.nfse_rate_limit_max_auto_retry_seconds = 0
    client = NfseClient(use_mock=False)
    session = _SequencedSession([_DummyResponse(status_code=429)])
    monkeypatch.setattr("app.clients.nfse_client.NfseClient._ensure_cert_tuple_ready", lambda *args, **kwargs: None)

    with pytest.raises(NfseRateLimitError) as exc_info:
        client._request_distribution_batch(session, ("cert.pem", "key.pem"), 22)

    error = exc_info.value
    assert error.retry_after_header is None
    assert error.retry_after_seconds == 420
    assert session.calls == 1


def test_rate_limit_stops_immediately_without_automatic_retry(monkeypatch, original_nfse_settings):
    settings.nfse_rate_limit_default_seconds = 300
    settings.nfse_rate_limit_max_auto_retry_seconds = 5
    client = NfseClient(use_mock=False)
    session = _SequencedSession(
        [
            _DummyResponse(status_code=429, headers={"Retry-After": "1"}),
            _DummyResponse(status_code=429, headers={"Retry-After": "30"}),
        ]
    )
    monkeypatch.setattr("app.clients.nfse_client.time_module.sleep", lambda seconds: None)
    monkeypatch.setattr("app.clients.nfse_client.NfseClient._ensure_cert_tuple_ready", lambda *args, **kwargs: None)

    with pytest.raises(NfseRateLimitError) as exc_info:
        client._request_distribution_batch(session, ("cert.pem", "key.pem"), 35)

    assert exc_info.value.retry_after_seconds == 1
    assert session.calls == 1


def test_official_pdf_candidate_url_matches_environment(original_nfse_settings):
    prod_client = NfseClient(use_mock=False, environment="producao")
    homol_client = NfseClient(use_mock=False, environment="homologacao")

    assert prod_client._build_official_pdf_candidate_urls("ABC123") == [
        "https://adn.nfse.gov.br/danfse/ABC123"
    ]
    assert homol_client._build_official_pdf_candidate_urls("ABC123") == [
        "https://adn.producaorestrita.nfse.gov.br/danfse/ABC123"
    ]


def test_official_pdf_download_rejects_wrong_content_type(monkeypatch, original_nfse_settings):
    client = NfseClient(use_mock=False, environment="producao")
    monkeypatch.setattr(client.cert_handler, "temporary_cert_tuple", lambda: _dummy_cert_tuple())
    monkeypatch.setattr(
        client,
        "_perform_get_request",
        lambda **kwargs: _PdfResponse(
            status_code=200,
            content=b"<html>ok</html>",
            content_type="text/html",
        ),
    )

    pdf = client._download_pdf_by_access_key_sync("ABC123")

    assert pdf is None


def test_distribution_fetch_does_not_rewrap_client_error_as_ssl(monkeypatch, original_nfse_settings):
    client = NfseClient(use_mock=False)
    monkeypatch.setattr(client.cert_handler, "temporary_cert_tuple", lambda: _dummy_cert_tuple())
    monkeypatch.setattr(
        client,
        "_request_distribution_batch",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            NfseClientError("dns failure", error_code="API_HTTP_ERROR", details={"technical_message": "dns failure"})
        ),
    )

    with pytest.raises(NfseClientError) as exc_info:
        client._fetch_distribution_batches_sync(
            "recebidas",
            db_now().date(),
            db_now().date(),
            None,
            350000000000000,
            1,
        )

    assert exc_info.value.error_code == "API_HTTP_ERROR"


async def test_get_nsu_for_date_uses_year_fallback_when_max_lookup_is_rate_limited(original_nfse_settings):
    settings.nfse_base_nsu = "0"
    client = NfseClient(use_mock=False)

    async def rate_limited_lookup(_nsu: int):
        raise NfseRateLimitError(
            endpoint="https://example.test/contribuintes/DFe/999999999999999",
            blocked_until=db_now() + timedelta(minutes=10),
            retry_after_seconds=600,
        )

    client.get_dfe_by_nsu = rate_limited_lookup  # type: ignore[method-assign]

    nsu = await client.get_nsu_for_date(db_now().date().replace(year=2026, month=6, day=1))

    assert nsu == 350_000_000_000_000


async def test_list_documents_expands_search_after_initial_nsu_miss(monkeypatch, original_nfse_settings):
    client = NfseClient(use_mock=False)
    client.search_mode = "smart"
    attempted_starts: list[int] = []

    monkeypatch.setattr(client.cert_handler, "validate", lambda: {"ok": True, "message": ""})

    async def fake_get_nsu_for_date(_target_date):
        return 400_000_000_000_000

    def fake_fetch(query_type, date_from, date_to, search_text, start_nsu, max_batches, progress_callback=None):
        attempted_starts.append(start_nsu)
        if start_nsu == 350_000_000_000_003:
            return NfseFetchResult(
                documents=[],
                start_nsu=start_nsu,
                end_nsu=start_nsu,
                batches_processed=1,
                last_nsu=start_nsu,
                next_nsu=start_nsu,
                reached_end=True,
                integration_status="real_official_distribution",
                documents_read=0,
                docs_in_period=0,
                api_documents_found=False,
                stop_reason="api_no_documents",
                adn_statuses=["NENHUM_DOCUMENTO_LOCALIZADO@404"],
            )
        if start_nsu == 0:
            return NfseFetchResult(
                documents=[],
                start_nsu=0,
                end_nsu=0,
                batches_processed=1,
                last_nsu=0,
                next_nsu=1,
                reached_end=True,
                integration_status="real_official_distribution",
                documents_read=0,
                docs_in_period=0,
                api_documents_found=False,
                stop_reason="api_no_documents",
                adn_statuses=["NENHUM_DOCUMENTO_LOCALIZADO@404"],
            )

        july_doc = NfseRemoteDocument(
            document_id="july-doc",
            number="9801",
            series="A1",
            issue_date=db_now().replace(year=2026, month=7, day=4, hour=9, minute=0, second=0, microsecond=0),
            query_type="recebidas",
            issuer_name="Fornecedor Julho",
            issuer_cnpj="11111111000111",
            recipient_name="Empresa",
            recipient_cnpj=settings.company_cnpj,
            nsu=400_000_000_000_123,
            xml_content="<xml />",
        )
        return NfseFetchResult(
            documents=[july_doc],
            start_nsu=start_nsu,
            end_nsu=400_000_000_000_123,
            batches_processed=2,
            last_nsu=400_000_000_000_123,
            next_nsu=400_000_000_000_124,
            reached_end=False,
            integration_status="real_official_distribution",
            documents_read=5,
            docs_in_period=1,
            api_documents_found=True,
            stop_reason="matching_documents_found",
            overall_date_min=july_doc.issue_date,
            overall_date_max=july_doc.issue_date,
            batch_date_min=july_doc.issue_date,
            batch_date_max=july_doc.issue_date,
            adn_documents_received=5,
            adn_statuses=["DOCUMENTOS_LOCALIZADOS@200"],
        )

    monkeypatch.setattr(client, "get_nsu_for_date", fake_get_nsu_for_date)
    monkeypatch.setattr(client, "_fetch_distribution_batches_sync", fake_fetch)

    result = await client.list_documents(
        query_type="recebidas",
        date_from=db_now().date().replace(year=2026, month=7, day=2),
        date_to=db_now().date().replace(year=2026, month=7, day=8),
        start_nsu=0,
    )

    assert result.docs_in_period == 1
    assert result.search_warning_code is None
    assert result.state_last_nsu == 400_000_000_000_123
    assert attempted_starts[0] == 400_000_000_000_000
    assert [attempt["start_nsu"] for attempt in result.search_attempts[:1]] == [400_000_000_000_000]


async def test_list_documents_returns_clean_no_documents_when_all_attempts_are_empty(monkeypatch, original_nfse_settings):
    client = NfseClient(use_mock=False)
    client.search_mode = "smart"
    attempted_starts: list[int] = []

    monkeypatch.setattr(client.cert_handler, "validate", lambda: {"ok": True, "message": ""})

    async def fake_get_nsu_for_date(_target_date):
        return 350_000_000_000_000

    monkeypatch.setattr(client, "get_nsu_for_date", fake_get_nsu_for_date)

    def fake_fetch(query_type, date_from, date_to, search_text, start_nsu, max_batches, progress_callback=None):
        attempted_starts.append(start_nsu)
        return NfseFetchResult(
            documents=[],
            start_nsu=start_nsu,
            end_nsu=start_nsu,
            batches_processed=1,
            last_nsu=start_nsu,
            next_nsu=start_nsu + 1,
            reached_end=True,
            integration_status="real_official_distribution",
            documents_read=0,
            docs_in_period=0,
            api_documents_found=False,
            stop_reason="api_no_documents",
            adn_statuses=["NENHUM_DOCUMENTO_LOCALIZADO@404"],
        )

    monkeypatch.setattr(client, "_fetch_distribution_batches_sync", fake_fetch)

    result = await client.list_documents(
        query_type="emitidas",
        date_from=db_now().date().replace(year=2026, month=7, day=2),
        date_to=db_now().date().replace(year=2026, month=7, day=8),
        start_nsu=0,
    )

    assert result.docs_in_period == 0
    assert result.search_warning_code is None
    assert len(result.search_attempts) >= 2
    assert attempted_starts[0] == 350_000_000_000_000


async def test_list_documents_does_not_expand_after_requested_nsu_has_no_documents(monkeypatch, original_nfse_settings):
    client = NfseClient(use_mock=False)
    attempted_starts: list[int] = []

    monkeypatch.setattr(client.cert_handler, "validate", lambda: {"ok": True, "message": ""})

    async def fake_get_nsu_for_date(_target_date):
        return 0

    old_issue_date = db_now().replace(year=2026, month=3, day=18, hour=8, minute=35, second=0, microsecond=0)
    july_issue_date = db_now().replace(year=2026, month=7, day=4, hour=9, minute=0, second=0, microsecond=0)

    def fake_fetch(query_type, date_from, date_to, search_text, start_nsu, max_batches, progress_callback=None):
        attempted_starts.append(start_nsu)
        if start_nsu == 350_000_000_000_003:
            return NfseFetchResult(
                documents=[],
                start_nsu=start_nsu,
                end_nsu=start_nsu,
                batches_processed=1,
                last_nsu=start_nsu,
                next_nsu=start_nsu,
                reached_end=True,
                integration_status="real_official_distribution",
                documents_read=0,
                docs_in_period=0,
                api_documents_found=False,
                stop_reason="api_no_documents",
                adn_statuses=["NENHUM_DOCUMENTO_LOCALIZADO@404"],
            )
        if start_nsu == 0:
            return NfseFetchResult(
                documents=[],
                start_nsu=0,
                end_nsu=5099,
                batches_processed=100,
                last_nsu=5099,
                next_nsu=5100,
                reached_end=False,
                integration_status="real_official_distribution",
                documents_read=4637,
                docs_in_period=0,
                api_documents_found=True,
                stop_reason="docs_outside_period",
                overall_date_min=db_now().replace(year=2022, month=12, day=1, hour=10, minute=38, second=20, microsecond=0),
                overall_date_max=old_issue_date,
                batch_date_min=old_issue_date,
                batch_date_max=old_issue_date,
                adn_documents_received=4637,
                filtered_out_by_date=2328,
                filtered_out_by_direction=2309,
                adn_statuses=["DOCUMENTOS_LOCALIZADOS@200"] * 100,
            )

        july_doc = NfseRemoteDocument(
            document_id="july-doc-2",
            number="9802",
            series="A1",
            issue_date=july_issue_date,
            query_type="recebidas",
            issuer_name="Fornecedor Julho",
            issuer_cnpj="11111111000111",
            recipient_name="Empresa",
            recipient_cnpj=settings.company_cnpj,
            nsu=5600,
            xml_content="<xml />",
        )
        return NfseFetchResult(
            documents=[july_doc],
            start_nsu=start_nsu,
            end_nsu=5600,
            batches_processed=15,
            last_nsu=5600,
            next_nsu=5601,
            reached_end=False,
            integration_status="real_official_distribution",
            documents_read=600,
            docs_in_period=1,
            api_documents_found=True,
            stop_reason="matching_documents_found",
            overall_date_min=old_issue_date,
            overall_date_max=july_issue_date,
            batch_date_min=old_issue_date,
            batch_date_max=july_issue_date,
            adn_documents_received=600,
            filtered_out_by_date=599,
            adn_statuses=["DOCUMENTOS_LOCALIZADOS@200"] * 15,
        )

    monkeypatch.setattr(client, "get_nsu_for_date", fake_get_nsu_for_date)
    monkeypatch.setattr(client, "_fetch_distribution_batches_sync", fake_fetch)

    result = await client.list_documents(
        query_type="recebidas",
        date_from=db_now().date().replace(year=2026, month=7, day=2),
        date_to=db_now().date().replace(year=2026, month=7, day=8),
        start_nsu=350_000_000_000_003,
    )

    assert result.docs_in_period == 0
    assert result.search_warning_code is None
    assert attempted_starts == [350_000_000_000_003]
    assert result.state_last_nsu == 350_000_000_000_003
    assert all(not attempt["reason"].startswith("search_expansion_") for attempt in result.search_attempts)

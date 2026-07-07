"""Focused tests for smart NFS-e search behavior."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from app.clients.nfse_client import NfseBatchScan, NfseClient, NfseNsuLookupResult, NfseRateLimitError, NfseRemoteDocument
from app.database import SessionLocal
from app.schemas import SyncRequest
from app.services.pdf_service import PdfResolution
from app.services.nfse_service import NfseService
from app.services.storage_service import SaveOutcome
from app.config import settings


async def test_binary_search_converges_to_expected_nsu_range():
    settings.use_mock_sefaz = False
    settings.nfse_search_mode = "smart"
    settings.nfse_smart_search_max_calls = 15

    client = NfseClient(use_mock=False)
    threshold_nsu = 210_000
    lookup_calls = {"mid": 0}

    async def fake_get_dfe_by_nsu(nsu: int):
        if nsu < 999_999_999_999_999:
            lookup_calls["mid"] += 1
        resolved_nsu = 320_000 if nsu >= 999_999_999_999_999 else nsu
        issue_date = datetime(2026, 5, 30, 9, 0) if resolved_nsu < threshold_nsu else datetime(2026, 6, 2, 9, 0)
        document = NfseRemoteDocument(
            document_id=f"doc-{resolved_nsu}",
            number=str(resolved_nsu),
            series=None,
            issue_date=issue_date,
            query_type="recebidas",
            issuer_name="Fornecedor",
            issuer_cnpj="11111111000111",
            recipient_name="Empresa",
            recipient_cnpj="12345678000195",
            nsu=resolved_nsu,
        )
        return NfseNsuLookupResult(requested_nsu=nsu, resolved_nsu=resolved_nsu, document=document)

    client.get_dfe_by_nsu = fake_get_dfe_by_nsu  # type: ignore[method-assign]
    start_nsu = await client.get_nsu_for_date(date(2026, 6, 1))

    assert start_nsu < threshold_nsu
    assert threshold_nsu - start_nsu <= 1500
    assert lookup_calls["mid"] <= 15


async def test_binary_search_failure_falls_back_to_sequential_mode():
    settings.use_mock_sefaz = False
    settings.nfse_search_mode = "smart"

    db = SessionLocal()
    service = NfseService(db)

    service._resolve_start_nsu = lambda query_type: (12_345, "state", None)  # type: ignore[method-assign]

    async def zero_search(_date_from: date):
        return 0

    service.client.get_nsu_for_date = zero_search  # type: ignore[method-assign]
    try:
        start_nsu, source, persisted = await service._resolve_search_start_nsu("recebidas", date_from=date(2026, 6, 1))
    finally:
        db.close()

    assert start_nsu == 12_345
    assert source == "state"
    assert persisted is None


async def test_base_nsu_env_has_priority_over_binary_search():
    settings.use_mock_sefaz = False
    settings.nfse_search_mode = "smart"
    original_base_nsu = settings.nfse_base_nsu
    settings.nfse_base_nsu = "350000000000000"

    db = SessionLocal()
    service = NfseService(db)

    async def fake_smart_search(_date_from: date):
        return 410_000_000_000_000

    service.client.get_nsu_for_date = fake_smart_search  # type: ignore[method-assign]
    try:
        start_nsu, source, persisted = await service._resolve_search_start_nsu("recebidas", date_from=date(2026, 6, 1))
    finally:
        settings.nfse_base_nsu = original_base_nsu
        db.close()

    assert start_nsu == 410_000_000_000_000
    assert source == "date_range_estimate"
    assert persisted is None


def test_stop_after_batches_past_period_limit_is_respected(monkeypatch):
    settings.use_mock_sefaz = False
    settings.nfse_real_stop_after_batches_past_period = 3
    client = NfseClient(use_mock=False)

    class _DummyContext:
        def __enter__(self):
            return ("cert.pem", "key.pem")

        def __exit__(self, exc_type, exc, tb):
            return False

    class _DummySession:
        def __init__(self):
            self.headers = {}

    monkeypatch.setattr(client.cert_handler, "temporary_cert_tuple", lambda: _DummyContext())
    monkeypatch.setattr("app.clients.nfse_client.requests.Session", _DummySession)
    monkeypatch.setattr(
        client,
        "_request_distribution_batch",
        lambda session, cert_tuple, nsu: {"StatusProcessamento": "DOCUMENTOS_LOCALIZADOS", "LoteDFe": [{"NSU": nsu + 1}]},
    )

    past_period_scan = NfseBatchScan(
        all_documents=[
            NfseRemoteDocument(
                document_id="future-1",
                number="1",
                series=None,
                issue_date=datetime(2026, 7, 10, 9, 0),
                query_type="recebidas",
                issuer_name="Fornecedor",
                issuer_cnpj="11111111000111",
                recipient_name="Empresa",
                recipient_cnpj="12345678000195",
            )
        ],
        filtered_documents=[],
        min_issue_date=datetime(2026, 7, 10, 9, 0),
        max_issue_date=datetime(2026, 7, 10, 9, 0),
    )
    scans = [past_period_scan, past_period_scan, past_period_scan, past_period_scan]
    monkeypatch.setattr(client, "_scan_distribution_batch", lambda **kwargs: scans.pop(0))

    result = client._fetch_distribution_batches_sync(
        "recebidas",
        date(2026, 6, 1),
        date(2026, 6, 15),
        None,
        100,
        10,
    )

    assert result.batches_processed == 3
    assert result.stop_reason == "period_surpassed"


async def test_pdf_rate_limit_does_not_interrupt_next_documents(monkeypatch):
    db = SessionLocal()
    service = NfseService(db)

    documents = [
        NfseRemoteDocument(
            document_id="doc-1",
            number="1",
            series=None,
            issue_date=datetime(2026, 6, 10, 9, 0),
            query_type="recebidas",
            issuer_name="Fornecedor 1",
            issuer_cnpj="11111111000111",
            recipient_name="Empresa",
            recipient_cnpj="12345678000195",
            nsu=101,
        ),
        NfseRemoteDocument(
            document_id="doc-2",
            number="2",
            series=None,
            issue_date=datetime(2026, 6, 11, 9, 0),
            query_type="recebidas",
            issuer_name="Fornecedor 2",
            issuer_cnpj="22222222000122",
            recipient_name="Empresa",
            recipient_cnpj="12345678000195",
            nsu=102,
        ),
    ]
    xml_processed: list[str] = []
    resolve_calls = {"count": 0}

    async def fake_persist_raw_cache(document, stats):
        return None

    async def fake_persist_xml(document, stats):
        xml_processed.append(document.number)
        stats.xml_saved += 1

    async def fake_resolve_pdf(client, document):
        resolve_calls["count"] += 1
        if document.nsu == 101:
            raise NfseRateLimitError(
                endpoint="https://adn.nfse.gov.br/contribuintes/DANFSE/abc",
                blocked_until=datetime(2026, 6, 15, 12, 0),
                retry_after_seconds=120,
            )
        return PdfResolution(
            content=b"%PDF-1.4\nfake\n%%EOF",
            used_fallback=False,
            source="official_api",
            strategy_code="A",
            strategy_label="A_API_OFICIAL",
        )

    monkeypatch.setattr(service, "_persist_raw_cache", fake_persist_raw_cache)
    monkeypatch.setattr(service, "_persist_xml", fake_persist_xml)
    monkeypatch.setattr(service.pdf_service, "resolve_pdf", fake_resolve_pdf)
    monkeypatch.setattr(
        service.storage_service,
        "save_pdf",
        lambda document, payload: SaveOutcome(
            status="saved",
            path=Path(f"C:/tmp/{document.number}.pdf"),
            content_hash="hash",
            size_bytes=len(payload),
            message="ok",
        ),
    )
    monkeypatch.setattr(service, "_ensure_document_index", lambda **kwargs: None)

    try:
        stats = await service._persist_documents(documents, SyncRequest(download_xml=True, download_pdf=True))
    finally:
        db.close()

    assert xml_processed == ["1", "2"]
    assert resolve_calls["count"] == 2
    assert stats.xml_saved == 2
    assert stats.pdf_saved == 1
    assert stats.pdf_rate_limited == 1
    assert stats.documents_failed == 0
    assert any("PDF bloqueado por rate limit (429)" in warning for warning in stats.warnings)

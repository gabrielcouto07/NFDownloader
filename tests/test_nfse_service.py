"""Focused tests for sequential NFS-e cursor behavior."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from app.clients.nfse_client import NfseBatchScan, NfseClient, NfseRateLimitError, NfseRemoteDocument
from app.database import SessionLocal
from app.models import NfseCursorState
from app.schemas import NsuResetRequest, SyncRequest
from app.services.pdf_service import PdfResolution
from app.services.nfse_service import NfseService
from app.services.storage_service import SaveOutcome
from app.config import settings


def test_sequential_cursor_starts_from_zero_when_no_state_exists():
    settings.use_mock_sefaz = False

    db = SessionLocal()
    service = NfseService(db)
    try:
        start_nsu, source, persisted, cursor_state = service._resolve_sequential_start_nsu("recebidas")
    finally:
        db.close()

    assert start_nsu == 0
    assert source == "database_cursor_default_zero"
    assert persisted is None
    assert cursor_state.last_consumed_nsu == "000000000000000"


def test_legacy_json_state_is_migrated_into_database_cursor():
    settings.use_mock_sefaz = False
    db = SessionLocal()
    service = NfseService(db)
    try:
        legacy_state = service.state_service.save_last_nsu(
            company_cnpj=settings.company_cnpj,
            query_type="recebidas",
            environment=settings.sefaz_env,
            last_nsu=321,
            next_nsu=322,
            last_batch_docs=10,
            last_batch_min_date=datetime(2026, 6, 1, 9, 0),
            last_batch_max_date=datetime(2026, 6, 2, 9, 0),
            batches_processed=2,
            documents_read=10,
            documents_in_period=1,
            stop_reason="batch_processed",
            rate_limited=False,
        )
        start_nsu, source, persisted, cursor_state = service._resolve_sequential_start_nsu("recebidas")
    finally:
        db.close()

    assert start_nsu == 322
    assert source == "database_cursor"
    assert persisted is not None
    assert persisted.last_nsu == legacy_state.last_nsu
    assert cursor_state.last_consumed_nsu == "000000000000321"


def test_manual_reset_updates_database_cursor():
    settings.use_mock_sefaz = False
    db = SessionLocal()
    service = NfseService(db)
    try:
        service._save_cursor_progress(
            query_type="recebidas",
            last_consumed_nsu=5925,
            last_batch_docs=6,
            last_batch_min_date=datetime(2026, 7, 3, 9, 0),
            last_batch_max_date=datetime(2026, 7, 9, 9, 0),
            batches_processed=1,
            documents_read=6,
            documents_in_period=5,
            stop_reason="matching_documents_found",
            rate_limited=False,
        )

        response = service.reset_nsu_state(
            NsuResetRequest(confirm=True, target_nsu="5917", tipo="recebidas")
        )
        start_nsu, source, _persisted, cursor_state = service._resolve_sequential_start_nsu("recebidas")
    finally:
        db.close()

    assert response.success is True
    assert response.current_nsu == "000000000005917"
    assert start_nsu == 5917
    assert source == "database_cursor"
    assert cursor_state.last_consumed_nsu == "000000000005916"
    assert cursor_state.last_stop_reason == "manual_reset"


def test_inactivity_warning_when_cursor_is_stale():
    settings.use_mock_sefaz = False

    db = SessionLocal()
    service = NfseService(db)
    try:
        cursor_state = NfseCursorState(
            company_cnpj=settings.company_cnpj,
            query_type="recebidas",
            sefaz_env=settings.sefaz_env,
            last_consumed_nsu="000000000000999",
            updated_at=datetime(2026, 4, 1, 12, 0),
        )
        warning = service._build_inactivity_warning(
            cursor_state,
            date_from=date(2026, 7, 2),
            date_to=date(2026, 7, 8),
        )
    finally:
        db.close()

    assert warning is not None
    assert "mais de 60 dias sem consulta" in warning
    assert "ultimos 90 dias" in warning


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


async def test_persist_documents_refuses_anything_outside_requested_filters(monkeypatch):
    db = SessionLocal()
    service = NfseService(db)
    saved_numbers: list[str] = []

    documents = [
        NfseRemoteDocument(
            document_id="wanted",
            number="10",
            series=None,
            issue_date=datetime(2026, 7, 5, 9, 0),
            query_type="recebidas",
            issuer_name="Fornecedor Certo",
            issuer_cnpj="11111111000111",
            recipient_name="Empresa",
            recipient_cnpj="12345678000195",
            nsu=10,
        ),
        NfseRemoteDocument(
            document_id="wrong-date",
            number="11",
            series=None,
            issue_date=datetime(2026, 6, 5, 9, 0),
            query_type="recebidas",
            issuer_name="Fornecedor Antigo",
            issuer_cnpj="22222222000122",
            recipient_name="Empresa",
            recipient_cnpj="12345678000195",
            nsu=11,
        ),
        NfseRemoteDocument(
            document_id="wrong-type",
            number="12",
            series=None,
            issue_date=datetime(2026, 7, 5, 9, 0),
            query_type="emitidas",
            issuer_name="Empresa",
            issuer_cnpj="12345678000195",
            recipient_name="Cliente",
            recipient_cnpj="33333333000133",
            nsu=12,
        ),
    ]

    async def fake_persist_raw_cache(document, stats):
        return None

    async def fake_persist_xml(document, stats):
        saved_numbers.append(document.number)
        stats.xml_saved += 1

    monkeypatch.setattr(service, "_persist_raw_cache", fake_persist_raw_cache)
    monkeypatch.setattr(service, "_persist_xml", fake_persist_xml)

    try:
        stats = await service._persist_documents(
            documents,
            SyncRequest(
                date_from=date(2026, 7, 1),
                date_to=date(2026, 7, 10),
                query_type="recebidas",
                download_xml=True,
                download_pdf=False,
                search_text="Fornecedor Certo",
            ),
        )
    finally:
        db.close()

    assert saved_numbers == ["10"]
    assert stats.xml_saved == 1

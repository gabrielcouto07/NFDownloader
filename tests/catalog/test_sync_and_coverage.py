import base64
import gzip
import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from app.adn.client import AdnDistributionClient
from app.adn.config import AdnClientConfig
from app.adn.exceptions import AdnRateLimitError
from app.catalog.coverage_service import CoverageService
from app.catalog.cursor_repository import CursorRepository, SyncAlreadyRunning
from app.catalog.document_repository import DocumentRepository
from app.catalog.inbox_repository import InboxRepository
from app.catalog.models import CoverageStatus
from app.catalog.processor import BatchProcessor
from app.catalog.sync_service import CatalogSyncService
from app.certificate.windows_store import CertificateHttpResponse
from app.nfse.models import DocumentDirection
from app.nfse.parser import NfseXmlParser
from app.persistence.database import LocalDatabase


CNPJ = "00902087300013"


def xml(*, number: str, issuer: str, recipient: str, day: str = "2026-07-13") -> bytes:
    return f"""<NFSe><infNFSe Id="NFSKEY{number}"><nNFSe>{number}</nNFSe><dEmi>{day}</dEmi>
    <emit><CNPJ>{issuer}</CNPJ><xNome>Prestador {number}</xNome></emit>
    <toma><CNPJ>{recipient}</CNPJ><xNome>Tomador {number}</xNome></toma>
    <vServ>{number}.00</vServ></infNFSe></NFSe>""".encode()


def response(items, *, status="DOCUMENTOS_LOCALIZADOS") -> bytes:
    return json.dumps(
        {
            "StatusProcessamento": status,
            "LoteDFe": items,
            "Alertas": [],
            "Erros": [],
            "TipoAmbiente": "HOMOLOGACAO",
            "DataHoraProcessamento": "2026-07-14T10:00:00-03:00",
        }
    ).encode()


def item(nsu: int, content: bytes, *, kind="NFSE") -> dict:
    return {
        "NSU": nsu,
        "ChaveAcesso": f"KEY{nsu}",
        "TipoDocumento": kind,
        "ArquivoXml": base64.b64encode(gzip.compress(content)).decode(),
    }


class QueueTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def get(self, url, *, headers=None, timeout_seconds=30):
        self.calls += 1
        value = self.responses.pop(0)
        if isinstance(value, CertificateHttpResponse):
            return value
        return CertificateHttpResponse(200, {}, value)


def components(tmp_path: Path, transport: QueueTransport):
    db = LocalDatabase(tmp_path / "catalog.db")
    db.initialize()
    client = AdnDistributionClient(AdnClientConfig.for_environment("homologacao"), transport)
    cursors = CursorRepository(db)
    inbox = InboxRepository(db, tmp_path / "cache")
    documents = DocumentRepository(db)
    coverage = CoverageService(db)
    processor = BatchProcessor(documents, inbox, NfseXmlParser(), tmp_path / "cache")
    sync = CatalogSyncService(
        client=client,
        cursors=cursors,
        inbox=inbox,
        processor=processor,
        coverage=coverage,
    )
    return db, client, cursors, inbox, documents, coverage, processor, sync


def test_one_distribution_sequence_populates_both_directions_and_local_query(tmp_path: Path) -> None:
    found = response(
        [
            item(1, xml(number="1", issuer="11222333000144", recipient=CNPJ)),
            item(2, xml(number="2", issuer=CNPJ, recipient="11222333000144")),
        ]
    )
    transport = QueueTransport([found, response([], status="NENHUM_DOCUMENTO_LOCALIZADO")])
    _, _, cursors, inbox, documents, coverage, _, sync = components(tmp_path, transport)

    result = sync.sync(CNPJ, "homologacao")

    assert result.batches == 2
    assert result.documents_cataloged == 2
    assert cursors.get_or_create(CNPJ, "homologacao").last_committed_nsu == 2
    assert all(batch.status == "processed" for batch in inbox.pending(CNPJ, "homologacao"))
    received = documents.query_by_period(
        company_cnpj=CNPJ,
        environment="homologacao",
        direction=DocumentDirection.RECEIVED,
        date_from=date(2026, 7, 13),
        date_to=date(2026, 7, 13),
        include_cancelled=True,
    )
    issued = documents.query_by_period(
        company_cnpj=CNPJ,
        environment="homologacao",
        direction=DocumentDirection.ISSUED,
        date_from=date(2026, 7, 13),
        date_to=date(2026, 7, 13),
        include_cancelled=True,
    )
    assert len(received) == len(issued) == 1
    assert coverage.assess(CNPJ, "homologacao", date(2026, 7, 13), date(2026, 7, 13)).status == CoverageStatus.FULL


def test_inbox_recovery_advances_cursor_and_avoids_repeat_call(tmp_path: Path) -> None:
    first_transport = QueueTransport([])
    _, client, cursors, inbox, documents, _, processor, _ = components(tmp_path, first_transport)
    raw = response([item(5, xml(number="5", issuer="11222333000144", recipient=CNPJ))])
    parsed = client.parse_batch_payload(raw, requested_nsu=0)
    inbox.save_received(CNPJ, "homologacao", parsed)
    next_transport = QueueTransport([])
    _, _, cursors2, _, documents2, _, _, sync2 = components(tmp_path, next_transport)

    result = sync2.sync(CNPJ, "homologacao", cancelled=lambda: True)

    assert result.cancelled is True
    assert next_transport.calls == 0
    assert cursors2.get_or_create(CNPJ, "homologacao").last_committed_nsu == 5
    assert len(documents2.query_by_period(
        company_cnpj=CNPJ, environment="homologacao", direction=DocumentDirection.RECEIVED,
        date_from=date(2026, 7, 13), date_to=date(2026, 7, 13), include_cancelled=True
    )) == 1


def test_terminal_empty_inbox_recovery_completes_load_without_http(tmp_path: Path) -> None:
    raw = response([], status="NENHUM_DOCUMENTO_LOCALIZADO")
    first_transport = QueueTransport([])
    _, client, _, inbox, _, _, _, _ = components(tmp_path, first_transport)
    parsed = client.parse_batch_payload(raw, requested_nsu=6, http_status=400)
    batch = inbox.save_received(CNPJ, "homologacao", parsed)
    inbox.mark_failed(batch.id, "E2220", "Nenhum documento localizado.")
    next_transport = QueueTransport([])
    _, _, _, inbox2, _, coverage, _, sync = components(tmp_path, next_transport)

    result = sync.sync(CNPJ, "homologacao")

    assert result.reached_current_end is True
    assert result.batches == 1
    assert next_transport.calls == 0
    assert inbox2.pending(CNPJ, "homologacao") == ()
    assert coverage.get(CNPJ, "homologacao").initial_load_completed is True


def test_duplicate_payload_and_documents_do_not_duplicate_catalog(tmp_path: Path) -> None:
    raw = response([item(1, xml(number="1", issuer="11222333000144", recipient=CNPJ))])
    transport = QueueTransport([raw, response([], status="NENHUM_DOCUMENTO_LOCALIZADO")])
    db, _, _, _, documents, _, _, sync = components(tmp_path, transport)
    sync.sync(CNPJ, "homologacao")
    with db.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM nfse_document").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM adn_inbox_batch WHERE last_nsu=1").fetchone()[0] == 1


def test_cursor_never_decreases_and_lock_blocks_concurrency(tmp_path: Path) -> None:
    _, _, cursors, _, _, _, _, _ = components(tmp_path, QueueTransport([]))
    cursors.get_or_create(CNPJ, "homologacao")
    cursors.advance(CNPJ, "homologacao", 10, http_status=200)
    with pytest.raises(ValueError):
        cursors.advance(CNPJ, "homologacao", 9, http_status=200)
    lease = cursors.acquire(CNPJ, "homologacao")
    try:
        with pytest.raises(SyncAlreadyRunning):
            cursors.acquire(CNPJ, "homologacao")
    finally:
        cursors.release(CNPJ, "homologacao", lease)


def test_429_persists_block_and_does_not_advance_cursor(tmp_path: Path) -> None:
    transport = QueueTransport([CertificateHttpResponse(429, {"retry-after": "60"}, b"")])
    _, _, cursors, _, _, _, _, sync = components(tmp_path, transport)

    with pytest.raises(AdnRateLimitError):
        sync.sync(CNPJ, "homologacao")

    cursor = cursors.get_or_create(CNPJ, "homologacao")
    assert cursor.last_committed_nsu == 0
    assert cursor.blocked_until and cursor.blocked_until > datetime.now(timezone.utc)
    with pytest.raises(AdnRateLimitError):
        sync.sync(CNPJ, "homologacao")
    assert transport.calls == 1


def test_invalid_and_unsupported_items_do_not_lose_valid_item(tmp_path: Path) -> None:
    bad = {"NSU": 2, "TipoDocumento": "NFSE", "ArquivoXml": "not-base64"}
    unsupported = item(3, b"<NFSe><infNFSe><nNFSe>3</nNFSe></infNFSe></NFSe>", kind="DPS")
    raw = response([
        item(1, xml(number="1", issuer="11222333000144", recipient=CNPJ)),
        bad,
        unsupported,
    ])
    transport = QueueTransport([raw, response([], status="NENHUM_DOCUMENTO_LOCALIZADO")])
    db, _, _, _, _, _, _, sync = components(tmp_path, transport)

    result = sync.sync(CNPJ, "homologacao")

    assert (result.documents_cataloged, result.failed, result.unsupported) == (1, 1, 1)
    with db.connect() as connection:
        statuses = {row[0] for row in connection.execute("SELECT status FROM adn_inbox_item")}
    assert {"cataloged", "failed", "unsupported"}.issubset(statuses)


def test_event_is_applied_after_base_document_even_when_listed_first(tmp_path: Path) -> None:
    event_xml = b"""<evento versao="1.00"><infEvento Id="EVT1">
      <pedRegEvento><infPedReg><chNFSe>KEY1</chNFSe>
      <e101101><xDesc>Cancelamento</xDesc></e101101>
      </infPedReg></pedRegEvento></infEvento></evento>"""
    event = item(2, event_xml, kind="EVENTO")
    event["TipoEvento"] = "CANCELAMENTO"
    raw = response([
        event,
        item(1, xml(number="1", issuer="11222333000144", recipient=CNPJ)),
    ])
    transport = QueueTransport([raw, response([], status="NENHUM_DOCUMENTO_LOCALIZADO")])
    db, _, _, _, documents, _, _, sync = components(tmp_path, transport)

    result = sync.sync(CNPJ, "homologacao")
    received = documents.query_by_period(
        company_cnpj=CNPJ,
        environment="homologacao",
        direction=DocumentDirection.RECEIVED,
        date_from=date(2026, 7, 13),
        date_to=date(2026, 7, 13),
        include_cancelled=True,
    )

    assert result.failed == 0
    assert len(received) == 1
    assert received[0].is_cancelled is True
    with db.connect() as connection:
        event_status = connection.execute(
            "SELECT status FROM adn_inbox_item WHERE document_type='EVENTO'"
        ).fetchone()[0]
    assert event_status == "event_applied"


def test_unknown_and_partial_coverage_never_claim_false_zero(tmp_path: Path) -> None:
    _, _, _, _, _, coverage, _, _ = components(tmp_path, QueueTransport([]))
    unknown = coverage.assess(CNPJ, "homologacao", date(2020, 1, 1), date(2020, 1, 2))

    assert unknown.status == CoverageStatus.UNKNOWN
    assert "não possui cobertura suficiente" in unknown.message

"""Focused tests for the production safeguards in the NFS-e client."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.clients.nfse_client import NfseClient, NfseRateLimitError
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


@pytest.fixture
def original_nfse_settings():
    snapshot = {
        "nfse_rate_limit_default_seconds": settings.nfse_rate_limit_default_seconds,
        "nfse_rate_limit_max_auto_retry_seconds": settings.nfse_rate_limit_max_auto_retry_seconds,
        "nfse_base_nsu": settings.nfse_base_nsu,
    }
    yield
    settings.nfse_rate_limit_default_seconds = snapshot["nfse_rate_limit_default_seconds"]
    settings.nfse_rate_limit_max_auto_retry_seconds = snapshot["nfse_rate_limit_max_auto_retry_seconds"]
    settings.nfse_base_nsu = snapshot["nfse_base_nsu"]


def test_rate_limit_uses_retry_after_header(original_nfse_settings):
    settings.nfse_rate_limit_default_seconds = 300
    settings.nfse_rate_limit_max_auto_retry_seconds = 0
    client = NfseClient(use_mock=False)
    session = _SequencedSession([_DummyResponse(status_code=429, headers={"Retry-After": "120"})])

    with pytest.raises(NfseRateLimitError) as exc_info:
        client._request_distribution_batch(session, ("cert.pem", "key.pem"), 15)

    error = exc_info.value
    assert error.retry_after_header == "120"
    assert error.retry_after_seconds == 120
    assert error.blocked_until >= db_now() + timedelta(seconds=119)
    assert session.calls == 1


def test_rate_limit_uses_fallback_when_retry_after_is_missing(original_nfse_settings):
    settings.nfse_rate_limit_default_seconds = 420
    settings.nfse_rate_limit_max_auto_retry_seconds = 0
    client = NfseClient(use_mock=False)
    session = _SequencedSession([_DummyResponse(status_code=429)])

    with pytest.raises(NfseRateLimitError) as exc_info:
        client._request_distribution_batch(session, ("cert.pem", "key.pem"), 22)

    error = exc_info.value
    assert error.retry_after_header is None
    assert error.retry_after_seconds == 420
    assert session.calls == 1


def test_rate_limit_performs_at_most_one_controlled_retry(monkeypatch, original_nfse_settings):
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

    with pytest.raises(NfseRateLimitError) as exc_info:
        client._request_distribution_batch(session, ("cert.pem", "key.pem"), 35)

    assert exc_info.value.retry_after_seconds == 30
    assert session.calls == 2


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

from __future__ import annotations

import pytest

from app.domain.enums import PortalStatus
from app.portal.exceptions import (
    PortalAuthenticationCancelled,
    PortalAuthenticationTimeout,
    PortalSessionError,
)
from app.portal.models import PortalStateSnapshot
from app.portal.session_manager import SessionManager


def snapshot(status: PortalStatus) -> PortalStateSnapshot:
    return PortalStateSnapshot(status, "www.nfse.gov.br", status.name.lower())


def sequence_session(states: list[PortalStateSnapshot]) -> SessionManager:
    session = SessionManager.__new__(SessionManager)
    remaining = iter(states)
    session.current_state = lambda: next(remaining)  # type: ignore[method-assign]
    return session


def test_polling_stops_when_dashboard_authentication_is_detected() -> None:
    changes = []
    session = sequence_session(
        [
            snapshot(PortalStatus.WAITING_LOGIN),
            snapshot(PortalStatus.WAITING_LOGIN),
            snapshot(PortalStatus.AUTHENTICATED_DASHBOARD),
        ]
    )

    result = session.wait_for_authentication(
        timeout_seconds=10,
        poll_interval_seconds=0.5,
        on_state_change=changes.append,
        sleep=lambda _: None,
        monotonic=lambda: 0,
    )

    assert result.status == PortalStatus.AUTHENTICATED_DASHBOARD
    assert [item.status for item in changes] == [
        PortalStatus.WAITING_LOGIN,
        PortalStatus.AUTHENTICATED_DASHBOARD,
    ]


def test_polling_honors_cancellation_before_reading_page() -> None:
    session = sequence_session([])

    with pytest.raises(PortalAuthenticationCancelled):
        session.wait_for_authentication(
            timeout_seconds=10,
            poll_interval_seconds=0.5,
            cancel_check=lambda: True,
            sleep=lambda _: None,
            monotonic=lambda: 0,
        )


def test_polling_honors_configured_timeout() -> None:
    session = sequence_session([snapshot(PortalStatus.WAITING_LOGIN)])
    elapsed = iter((0.0, 2.0))

    with pytest.raises(PortalAuthenticationTimeout):
        session.wait_for_authentication(
            timeout_seconds=1,
            poll_interval_seconds=0.5,
            sleep=lambda _: None,
            monotonic=lambda: next(elapsed),
        )


def test_session_expiration_interrupts_authentication_polling() -> None:
    session = sequence_session([snapshot(PortalStatus.SESSION_EXPIRED)])

    with pytest.raises(PortalSessionError, match="sessão expirou"):
        session.wait_for_authentication(
            timeout_seconds=10,
            poll_interval_seconds=0.5,
            sleep=lambda _: None,
            monotonic=lambda: 0,
        )

"""Expected, user-actionable failures from a notes query."""

from __future__ import annotations

from app.portal.exceptions import PortalError


class QueryError(PortalError):
    pass


class QueryCancelled(QueryError):
    pass


class QueryTimeout(QueryError):
    pass


class QuerySessionExpired(QueryError):
    pass


class QueryCaptchaRequired(QueryError):
    pass


class QueryLayoutChanged(QueryError):
    pass

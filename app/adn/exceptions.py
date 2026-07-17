"""Typed failures from the isolated ADN client."""

from __future__ import annotations

from datetime import datetime


class AdnError(RuntimeError):
    error_code = "ADN_ERROR"


class AdnAuthenticationError(AdnError):
    error_code = "AUTHENTICATION"


class AdnCertificateError(AdnError):
    error_code = "CERTIFICATE"


class AdnRateLimitError(AdnError):
    error_code = "RATE_LIMIT"

    def __init__(self, message: str, *, blocked_until: datetime, retry_after_seconds: int):
        self.blocked_until = blocked_until
        self.retry_after_seconds = retry_after_seconds
        super().__init__(message)


class AdnRejectionError(AdnError):
    error_code = "REJECTION"

    def __init__(
        self,
        message: str,
        *,
        codes: tuple[str, ...] = (),
        raw_payload: bytes | None = None,
        http_status: int = 200,
    ):
        self.codes = codes
        self.raw_payload = raw_payload
        self.http_status = http_status
        super().__init__(message)


class AdnUnavailableError(AdnError):
    error_code = "UNAVAILABLE"


class AdnUnexpectedResponseError(AdnError):
    error_code = "UNEXPECTED_RESPONSE"


class AdnTimeoutError(AdnError):
    error_code = "TIMEOUT"


class AdnConfigurationError(AdnError):
    error_code = "CONFIGURATION"

"""Certificate provider abstraction used by production and tests."""

from __future__ import annotations

from typing import Protocol

from app.certificate.models import CertificateInfo


class CertificateProvider(Protocol):
    def list_certificates(self) -> tuple[CertificateInfo, ...]: ...

    def get_certificate(self, thumbprint: str) -> CertificateInfo | None: ...

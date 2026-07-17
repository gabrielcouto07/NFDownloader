"""Credential-free certificate metadata exposed to the application."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone


CLIENT_AUTH_OID = "1.3.6.1.5.5.7.3.2"


def normalize_tax_id(value: str | None) -> str | None:
    normalized = "".join(char for char in str(value or "").upper() if char.isalnum())
    return normalized or None


def mask_cnpj(value: str | None) -> str:
    normalized = normalize_tax_id(value)
    if not normalized:
        return "Não identificado"
    if len(normalized) >= 14:
        return f"**.{normalized[2:5]}.{normalized[5:8]}/****-{normalized[-2:]}"
    if len(normalized) <= 4:
        return "*" * len(normalized)
    return f"{'*' * (len(normalized) - 4)}{normalized[-4:]}"


@dataclass(frozen=True)
class CertificateInfo:
    """Public metadata only; the private key never leaves Windows."""

    thumbprint: str
    friendly_name: str
    cnpj: str | None
    issuer: str
    valid_from: datetime
    valid_to: datetime
    has_private_key: bool
    enhanced_key_usages: tuple[str, ...]
    trusted: bool
    store_location: str = "CurrentUser"
    store_name: str = "MY"

    @property
    def masked_cnpj(self) -> str:
        return mask_cnpj(self.cnpj)

    @property
    def supports_client_authentication(self) -> bool:
        return not self.enhanced_key_usages or CLIENT_AUTH_OID in self.enhanced_key_usages

    @property
    def is_currently_valid(self) -> bool:
        now = datetime.now(timezone.utc)
        start = self.valid_from if self.valid_from.tzinfo else self.valid_from.replace(tzinfo=timezone.utc)
        end = self.valid_to if self.valid_to.tzinfo else self.valid_to.replace(tzinfo=timezone.utc)
        return start <= now <= end

    @property
    def status_label(self) -> str:
        if not self.is_currently_valid:
            return "Vencido ou ainda não vigente"
        if not self.has_private_key:
            return "Chave privada indisponível"
        if not self.supports_client_authentication:
            return "Uso de autenticação do cliente ausente"
        if not self.trusted:
            return "Cadeia não confiável"
        return "Pronto"


@dataclass(frozen=True)
class CertificateValidation:
    valid: bool
    message: str
    certificate: CertificateInfo

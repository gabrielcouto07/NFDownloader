"""Selection and business validation for installed certificates."""

from __future__ import annotations

import re

from app.certificate.models import CertificateInfo, CertificateValidation, normalize_tax_id
from app.certificate.provider import CertificateProvider


class CertificateStoreService:
    def __init__(self, provider: CertificateProvider):
        self.provider = provider

    def list_certificates(self) -> tuple[CertificateInfo, ...]:
        return tuple(
            sorted(
                self.provider.list_certificates(),
                key=lambda item: (item.status_label != "Pronto", item.valid_to),
            )
        )

    def validate(
        self,
        thumbprint: str,
        *,
        company_cnpj: str | None = None,
    ) -> CertificateValidation:
        normalized_thumbprint = re.sub(r"[^0-9A-F]", "", thumbprint.upper())
        certificate = self.provider.get_certificate(normalized_thumbprint)
        if certificate is None:
            raise ValueError("O certificado selecionado não está mais instalado no Windows.")
        problems: list[str] = []
        if not certificate.is_currently_valid:
            problems.append("certificado vencido ou ainda não vigente")
        if not certificate.has_private_key:
            problems.append("chave privada indisponível")
        if not certificate.supports_client_authentication:
            problems.append("uso de autenticação do cliente ausente")
        if not certificate.trusted:
            problems.append("cadeia de certificação não confiável")
        expected = normalize_tax_id(company_cnpj)
        actual = normalize_tax_id(certificate.cnpj)
        if expected and actual and expected != actual and expected[:8] != actual[:8]:
            problems.append("CNPJ não corresponde à empresa consultada")
        if problems:
            return CertificateValidation(False, "; ".join(problems) + ".", certificate)
        return CertificateValidation(True, "Certificado pronto para uso.", certificate)

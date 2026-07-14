"""Classify after XML parsing; distribution is never queried by direction."""

from __future__ import annotations

from app.certificate.models import normalize_tax_id
from app.nfse.models import Classification, DocumentDirection, ParsedNfse


def classify_direction(parsed: ParsedNfse, company_cnpj: str) -> Classification:
    company = normalize_tax_id(company_cnpj)
    if not company:
        return Classification(DocumentDirection.UNDEFINED, "cnpj_consulta_ausente")
    roles: list[str] = []
    if normalize_tax_id(parsed.recipient.cnpj) == company:
        roles.append("tomador")
    if normalize_tax_id(parsed.intermediary.cnpj) == company:
        roles.append("intermediario")
    if normalize_tax_id(parsed.issuer.cnpj) == company:
        roles.append("prestador")
    suffix = f"_multiplos_papeis_{'_'.join(roles)}" if len(roles) > 1 else ""
    if "tomador" in roles:
        return Classification(
            DocumentDirection.RECEIVED,
            "cnpj_consulta_como_tomador" + suffix,
        )
    if "intermediario" in roles:
        return Classification(
            DocumentDirection.RECEIVED,
            "cnpj_consulta_como_intermediario" + suffix,
        )
    if "prestador" in roles:
        return Classification(
            DocumentDirection.ISSUED,
            "cnpj_consulta_como_prestador" + suffix,
        )
    return Classification(
        DocumentDirection.UNDEFINED,
        "cnpj_consulta_nao_encontrado_nos_papeis",
    )

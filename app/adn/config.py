"""Immutable allow-listed configuration for official ADN environments."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from urllib.parse import urlsplit


class AdnEnvironment(str, Enum):
    HOMOLOGATION = "homologacao"
    PRODUCTION = "producao"


OFFICIAL_ADN_BASE_URLS = {
    AdnEnvironment.HOMOLOGATION: "https://adn.producaorestrita.nfse.gov.br/contribuintes",
    AdnEnvironment.PRODUCTION: "https://adn.nfse.gov.br/contribuintes",
}
OFFICIAL_DANFSE_BASE_URLS = {
    AdnEnvironment.HOMOLOGATION: "https://adn.producaorestrita.nfse.gov.br/danfse",
    AdnEnvironment.PRODUCTION: "https://adn.nfse.gov.br/danfse",
}


@dataclass(frozen=True)
class AdnClientConfig:
    environment: AdnEnvironment
    base_url: str
    danfse_base_url: str
    timeout_seconds: int = 30
    rate_limit_default_seconds: int = 900

    @classmethod
    def for_environment(
        cls,
        environment: AdnEnvironment | str,
        *,
        timeout_seconds: int = 30,
        rate_limit_default_seconds: int = 900,
    ) -> "AdnClientConfig":
        normalized = (
            environment
            if isinstance(environment, AdnEnvironment)
            else AdnEnvironment(str(environment).strip().lower())
        )
        return cls(
            normalized,
            OFFICIAL_ADN_BASE_URLS[normalized],
            OFFICIAL_DANFSE_BASE_URLS[normalized],
            timeout_seconds=max(1, int(timeout_seconds)),
            rate_limit_default_seconds=max(1, int(rate_limit_default_seconds)),
        )

    def validate(self) -> None:
        expected = OFFICIAL_ADN_BASE_URLS.get(self.environment)
        expected_pdf = OFFICIAL_DANFSE_BASE_URLS.get(self.environment)
        if self.base_url.rstrip("/") != expected or self.danfse_base_url.rstrip("/") != expected_pdf:
            raise ValueError("A configuração aponta para um domínio ADN não oficial.")
        for value in (self.base_url, self.danfse_base_url):
            parsed = urlsplit(value)
            if parsed.scheme != "https" or parsed.query or parsed.fragment:
                raise ValueError("A configuração oficial deve usar HTTPS sem parâmetros.")

    @property
    def allowed_hosts(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                {
                    urlsplit(self.base_url).hostname or "",
                    urlsplit(self.danfse_base_url).hostname or "",
                }
            )
        )

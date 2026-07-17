from datetime import datetime, timedelta, timezone

from app.certificate.models import CertificateInfo
from app.certificate.service import CertificateStoreService
from app.certificate.windows_store import FakeCertificateProvider


def certificate(**changes) -> CertificateInfo:
    now = datetime.now(timezone.utc)
    values = {
        "thumbprint": "A" * 40,
        "friendly_name": "Empresa Teste",
        "cnpj": "00902087300013",
        "issuer": "AC Teste",
        "valid_from": now - timedelta(days=1),
        "valid_to": now + timedelta(days=30),
        "has_private_key": True,
        "enhanced_key_usages": ("1.3.6.1.5.5.7.3.2",),
        "trusted": True,
    }
    values.update(changes)
    return CertificateInfo(**values)


def test_lists_and_selects_certificate_without_private_material() -> None:
    item = certificate()
    service = CertificateStoreService(FakeCertificateProvider((item,)))

    assert service.list_certificates() == (item,)
    assert service.validate(item.thumbprint).valid is True
    assert "00902087300013" not in item.masked_cnpj
    assert not hasattr(item, "private_key")


def test_rejects_expired_missing_key_wrong_usage_and_untrusted() -> None:
    now = datetime.now(timezone.utc)
    candidates = (
        certificate(thumbprint="1" * 40, valid_to=now - timedelta(seconds=1)),
        certificate(thumbprint="2" * 40, has_private_key=False),
        certificate(thumbprint="3" * 40, enhanced_key_usages=("1.2.3",)),
        certificate(thumbprint="4" * 40, trusted=False),
    )
    service = CertificateStoreService(FakeCertificateProvider(candidates))

    assert all(not service.validate(item.thumbprint).valid for item in candidates)


def test_rejects_unrelated_company_but_accepts_same_root() -> None:
    item = certificate()
    service = CertificateStoreService(FakeCertificateProvider((item,)))

    assert service.validate(item.thumbprint, company_cnpj="00902087999999").valid
    assert not service.validate(item.thumbprint, company_cnpj="11222333000144").valid

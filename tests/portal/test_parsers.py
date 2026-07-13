from datetime import datetime
from decimal import Decimal

from app.portal.parsers import (
    normalize_text,
    parse_cnpj_from_text,
    parse_competence,
    parse_currency_br,
    parse_portal_date,
    parse_portal_datetime,
    parse_situation,
)


def test_normalize_text_and_cnpj_split() -> None:
    assert normalize_text("  00.746.905/0006-10  -  Empresa Fictícia ") == (
        "00.746.905/0006-10 - Empresa Fictícia"
    )
    assert parse_cnpj_from_text("00.746.905/0006-10 - Empresa Fictícia") == (
        "00746905000610",
        "Empresa Fictícia",
    )


def test_portal_dates_and_competence() -> None:
    assert parse_portal_datetime("13/07/26 11:35") == datetime(2026, 7, 13, 11, 35)
    assert parse_portal_datetime("13/07/2026 11:35") == datetime(2026, 7, 13, 11, 35)
    assert parse_portal_date("13/07/2026")
    assert parse_competence("07/2026") == "07/2026"


def test_currency_and_cancelled_situation() -> None:
    assert parse_currency_br("R$ 2.541,50") == Decimal("2541.50")
    assert parse_currency_br("9.798,90") == Decimal("9798.90")
    assert parse_currency_br("81,55") == Decimal("81.55")
    assert parse_situation("Cancelada") == ("Cancelada", True)

from datetime import date

from app.downloads.naming import build_note_base_name, build_note_file_name, sanitize_component


def test_xml_and_pdf_share_windows_safe_base_name() -> None:
    base = build_note_base_name(
        issue_date=date(2026, 7, 13),
        note_number="12/345:ABC",
        issuer_cnpj="00.902.087/3000-13",
    )

    xml_name = build_note_file_name(base, "xml")
    pdf_name = build_note_file_name(base, ".PDF")

    assert xml_name.removesuffix(".xml") == pdf_name.removesuffix(".pdf")
    assert all(char not in xml_name for char in '<>:"/\\|?*')


def test_cancelled_name_is_explicit_and_length_is_bounded() -> None:
    base = build_note_base_name(
        issue_date=None,
        note_number="A" * 300,
        issuer_cnpj=None,
        cancelled=True,
    )

    assert base.startswith("NFSE-CANCELADA-")
    assert len(base) <= 180
    assert sanitize_component("CON") == "_CON"


def test_missing_number_uses_stable_short_hash() -> None:
    first = build_note_base_name(
        issue_date=date(2026, 7, 13),
        note_number=None,
        issuer_cnpj=None,
        fallback_identity="portal-row-one",
    )
    second = build_note_base_name(
        issue_date=date(2026, 7, 13),
        note_number=None,
        issuer_cnpj=None,
        fallback_identity="portal-row-two",
    )

    assert "SEM-NUMERO-" in first
    assert first != second

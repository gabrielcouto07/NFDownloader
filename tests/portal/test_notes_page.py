from datetime import date
from pathlib import Path

from app.domain.enums import DownloadFormat, NoteDirection
from app.domain.operation import QueryFilters
from app.portal.models import PortalBrowserConfig
from app.portal.pages.received_notes_page import ReceivedNotesPage


class FakeLocator:
    def __init__(self, *, texts=(), attributes=None):
        self.texts = list(texts)
        self.attributes = attributes or {}

    def count(self):
        return len(self.texts) if self.texts else (1 if self.attributes else 0)

    @property
    def first(self):
        return self

    def nth(self, _index):
        return self

    def all_inner_texts(self):
        return list(self.texts)

    def locator(self, _selector):
        return FakeLocator()

    def get_attribute(self, name):
        return self.attributes.get(name)

    def get_by_text(self, _text, exact=True):
        return FakeLocator()


class FakeRow:
    def __init__(self):
        self.cells = FakeLocator(
            texts=[
                "13/07/26 11:35",
                "00.746.905/0006-10 - Empresa Fictícia",
                "07/2026",
                "R$ 2.541,50",
                "Ativa",
                "Ações",
            ]
        )

    def locator(self, selector):
        if selector == "th,td":
            return self.cells
        if selector == "a":
            return FakeLocator(attributes={"href": "/notas/fixture-1"})
        return FakeLocator()

    def get_by_text(self, text, exact=True):
        return FakeLocator(texts=[text]) if text == "Download XML" else FakeLocator(texts=[])


def config(tmp_path: Path) -> PortalBrowserConfig:
    return PortalBrowserConfig(
        automation_enabled=True,
        base_url="https://www.nfse.gov.br/EmissorNacional/Login",
        allowed_hosts=("www.nfse.gov.br",),
        user_data_dir=tmp_path / "profile",
        download_temp_dir=tmp_path / "downloads",
        diagnostics_dir=tmp_path / "diagnostics",
        headless=False,
    )


def test_realistic_row_is_converted_to_portal_note(tmp_path: Path) -> None:
    page = ReceivedNotesPage(object(), config(tmp_path))
    note = page._row_to_note(
        FakeRow(),
        FakeRow().cells.texts,
        page_number=1,
        row_index=0,
    )
    assert note.portal_id == "/notas/fixture-1"
    assert note.issuer_cnpj == "00746905000610"
    assert note.issuer_name == "Empresa Fictícia"
    assert note.competence == "07/2026"
    assert str(note.service_value) == "2541.50"
    assert note.xml_available is True


def test_query_filter_period_validation_is_applied_before_browser_action() -> None:
    filters = QueryFilters(
        direction=NoteDirection.RECEIVED,
        date_from=date(2026, 7, 1),
        date_to=date(2026, 8, 1),
        file_format=DownloadFormat.BOTH,
    )
    try:
        filters.validate()
    except ValueError as exc:
        assert "30 dias" in str(exc)
    else:
        raise AssertionError("período acima de 30 dias deveria falhar")

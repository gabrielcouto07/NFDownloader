from datetime import date
from pathlib import Path

import pytest

from app.domain.enums import DownloadFormat, NoteDirection
from app.domain.note import PortalNote
from app.domain.operation import QueryFilters
from app.portal.models import PortalBrowserConfig, ResultTableState
from app.portal.pages.received_notes_page import ReceivedNotesPage
from app.portal.query_errors import QueryLayoutChanged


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
    assert note.portal_id is not None and note.portal_id.startswith("href:")
    assert note.detail_url == "/notas/fixture-1"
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


class ElementLocator:
    def __init__(self, elements=()):
        self.elements = list(elements)

    @property
    def first(self):
        return self.nth(0)

    def count(self):
        return len(self.elements)

    def nth(self, index):
        return self.elements[index]


class FakeAction:
    def __init__(self, attributes):
        self.attributes = attributes

    def get_attribute(self, name):
        return self.attributes.get(name)


class RealisticFakeRow:
    def __init__(self, cells, *, action_attributes=None, visible=True):
        self.cells = list(cells)
        self.action = FakeAction(
            action_attributes
            or {"href": "javascript:void(0)", "onclick": "abrirModal()"}
        )
        self.visible = visible

    def locator(self, selector):
        if selector == "th,td":
            return FakeLocator(texts=self.cells)
        if selector in {
            "a",
            "a,button,[data-id],[data-chave],[data-key],[data-nfse]",
        }:
            return ElementLocator([self.action])
        return ElementLocator()

    def get_attribute(self, _name):
        return None

    def get_by_text(self, text, exact=True):
        del exact
        available = text == "Download XML"
        return FakeLocator(texts=[text] if available else [])

    def is_visible(self):
        return self.visible


class FakeTable:
    HEADERS = [
        "Geração",
        "Emitida por",
        "Competência",
        "Preço Serviço",
        "Situação",
        "Ações",
    ]

    def __init__(self, rows):
        self.rows = list(rows)

    def count(self):
        return 1

    def is_visible(self):
        return True

    def locator(self, selector):
        if selector == "tbody tr":
            return ElementLocator(self.rows)
        if selector in {"thead th", "thead th, tr th"}:
            return FakeLocator(texts=self.HEADERS)
        if selector == "tbody":
            return ElementLocator([object()])
        return ElementLocator()


class FakeTablePage:
    def __init__(self, rows):
        self.table = FakeTable(rows)
        self.table_locator_calls = 0

    def locator(self, selector):
        if selector == "table":
            self.table_locator_calls += 1
            return ElementLocator([self.table])
        return ElementLocator()

    def get_by_role(self, *_args, **_kwargs):
        return ElementLocator()


def realistic_cells(minute: int) -> list[str]:
    return [
        f"13/07/26 11:{minute:02d}",
        "00.746.905/0006-10 - Empresa Fictícia",
        "07/2026",
        "R$ 81,55",
        "Ativa",
        "Ações",
    ]


def test_six_real_rows_with_repeated_action_href_remain_six_notes(tmp_path: Path) -> None:
    rows = [RealisticFakeRow(realistic_cells(minute)) for minute in range(6)]
    browser_page = FakeTablePage(rows)
    notes_page = ReceivedNotesPage(browser_page, config(tmp_path))

    notes = notes_page._read_rows(page_number=1)

    assert len(notes) == 6
    assert all(note.portal_id is None for note in notes)
    assert len({notes_page._note_identity(note) for note in notes}) == 6
    assert all(note.issuer_cnpj == "00746905000610" for note in notes)
    assert all(str(note.service_value) == "81.55" for note in notes)


def test_missing_or_invalid_optional_field_does_not_discard_note(tmp_path: Path) -> None:
    rows = [
        RealisticFakeRow(["data inválida", "", "", "valor?", "", "Ações"]),
    ]
    notes_page = ReceivedNotesPage(FakeTablePage(rows), config(tmp_path))

    notes = notes_page._read_rows(page_number=1)

    assert len(notes) == 1
    assert notes[0].generated_at is None
    assert notes[0].issuer_cnpj is None
    assert notes[0].service_value is None


def stable_state(count: int, token: str, *, no_results: bool = False) -> ResultTableState:
    return ResultTableState(
        result_count=count,
        no_results=no_results,
        loading_finished=True,
        layout_changed=False,
        session_expired=False,
        captcha_required=False,
        table_count=1,
        tbody_count=1,
        visible_count=count,
        signature=(token,) if count else (),
    )


class SequencedStatePage(ReceivedNotesPage):
    def __init__(self, states, page_config):
        super().__init__(FakeTablePage([]), page_config)
        self.states = iter(states)
        self.capture_calls = 0

    def _capture_result_state(self):
        self.capture_calls += 1
        return next(self.states)

    def _wait_short(self):
        pass


def test_result_count_must_stabilize_before_reading(tmp_path: Path) -> None:
    page_config = config(tmp_path)
    page = SequencedStatePage(
        [
            stable_state(1, "old"),
            stable_state(6, "new"),
            stable_state(6, "new"),
            stable_state(6, "new"),
        ],
        page_config,
    )

    state = page.wait_for_results_stable()

    assert state.result_count == 6
    assert page.capture_calls == 4


def test_empty_table_also_waits_for_stability(tmp_path: Path) -> None:
    empty = stable_state(0, "", no_results=True)
    page = SequencedStatePage([empty, empty, empty], config(tmp_path))

    state = page.wait_for_results_stable()

    assert state.no_results is True
    assert state.result_count == 0


class FakeNext:
    def __init__(self, owner):
        self.owner = owner

    def click(self):
        self.owner.current += 1

    def is_disabled(self):
        return False

    def get_attribute(self, _name):
        return None

    def locator(self, _selector):
        return ElementLocator()


class PaginatedNotesPage(ReceivedNotesPage):
    def __init__(self, pages, page_config):
        super().__init__(object(), page_config)
        self.pages = pages
        self.current = 0

    def wait_for_results_stable(self):
        notes = self.pages[self.current]
        return stable_state(
            len(notes),
            "|".join(note.row_signature or "" for note in notes),
        )

    def _read_rows(self, page_number):
        return [replace_note_page(note, page_number) for note in self.pages[self.current]]

    def _next_control(self):
        return FakeNext(self) if self.current + 1 < len(self.pages) else None

    def _wait_page_change(self, _before):
        pass


def replace_note_page(note: PortalNote, page: int) -> PortalNote:
    return PortalNote(
        **{
            **note.__dict__,
            "source_page": page,
        }
    )


def test_pagination_accumulates_pages_without_duplicating_notes(tmp_path: Path) -> None:
    first = PortalNote(portal_id="A", row_signature="row-a")
    duplicate = PortalNote(portal_id="B", row_signature="row-b")
    last = PortalNote(portal_id="C", row_signature="row-c")
    page = PaginatedNotesPage(
        [[first, duplicate], [duplicate, last]],
        config(tmp_path),
    )

    notes = page.collect_all()

    assert [note.portal_id for note in notes] == ["A", "B", "C"]
    assert [note.source_page for note in notes] == [1, 1, 2]


def test_pagination_detects_repeated_page_instead_of_looping(tmp_path: Path) -> None:
    note = PortalNote(portal_id="A", row_signature="same-page")
    page = PaginatedNotesPage([[note], [note]], config(tmp_path))

    with pytest.raises(QueryLayoutChanged, match="repetiu"):
        page.collect_all()


def test_table_locator_is_recreated_after_each_read(tmp_path: Path) -> None:
    browser_page = FakeTablePage([RealisticFakeRow(realistic_cells(1))])
    page = ReceivedNotesPage(browser_page, config(tmp_path))

    page._read_rows(1)
    page._read_rows(1)

    assert browser_page.table_locator_calls >= 2


def test_fast_snapshot_uses_only_structural_counts_and_hashes(tmp_path: Path) -> None:
    class EvaluatedTable:
        def evaluate(self, script):
            assert "SHA-256" in script
            return {
                "tbody_count": 2,
                "rows": [
                    {"visible": True, "signature": "hash-a"},
                    {"visible": False, "signature": "hash-b"},
                ],
            }

    page = ReceivedNotesPage(object(), config(tmp_path))

    assert page._fast_table_snapshot(EvaluatedTable()) == (
        2,
        1,
        ["hash-a", "hash-b"],
    )


def test_complete_table_is_extracted_in_one_browser_evaluation(tmp_path: Path) -> None:
    class BatchTable(FakeTable):
        def __init__(self):
            super().__init__([])
            self.evaluate_calls = 0

        def evaluate(self, script):
            self.evaluate_calls += 1
            assert "xml_available" in script
            return {
                "headers": self.HEADERS,
                "rows": [
                    {
                        "visible": True,
                        "cells": realistic_cells(minute),
                        "attributes": {},
                        "actions": [
                            {
                                "tag": "a",
                                "attributes": {
                                    "href": "javascript:void(0)",
                                    "onclick": "abrirModal()",
                                },
                            }
                        ],
                        "xml_available": True,
                        "pdf_available": False,
                    }
                    for minute in range(6)
                ],
            }

    browser_page = FakeTablePage([])
    browser_page.table = BatchTable()
    page = ReceivedNotesPage(browser_page, config(tmp_path))

    notes = page._read_rows(1)

    assert len(notes) == 6
    assert browser_page.table.evaluate_calls == 1
    assert len({page._note_identity(note) for note in notes}) == 6


def test_state_returned_after_filter_is_not_stabilized_twice(tmp_path: Path) -> None:
    class InitialStatePage(ReceivedNotesPage):
        def __init__(self, page_config):
            super().__init__(object(), page_config)

        def wait_for_results_stable(self):
            raise AssertionError("a tabela não deveria ser estabilizada novamente")

        def _read_rows(self, page_number):
            return [PortalNote(portal_id="one", row_signature="one", source_page=page_number)]

        def _next_control(self):
            return None

    page = InitialStatePage(config(tmp_path))

    notes = page.collect_all(initial_state=stable_state(1, "one"))

    assert len(notes) == 1


def test_known_headers_disable_incorrect_positional_date_fallback(tmp_path: Path) -> None:
    page = ReceivedNotesPage(object(), config(tmp_path))
    row = RealisticFakeRow(["12345", "Empresa", "07/2026", "R$ 81,55", "Ativa"])

    note = page._row_to_note(
        row,
        row.cells,
        page_number=1,
        row_index=0,
        column_map={"number": 0, "competence": 2, "value": 3, "situation": 4},
    )

    assert note.note_number == "12345"
    assert note.generated_at is None
    assert note.issue_date is None

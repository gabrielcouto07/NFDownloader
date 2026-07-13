import json

from app.portal.diagnostics import (
    sanitize_structural_value,
    write_inspection_checklist,
    write_safe_runtime_inventory,
)


def test_checklist_has_targets_but_no_page_or_session_data(tmp_path) -> None:
    path = write_inspection_checklist(tmp_path)
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["contains_page_data"] is False
    assert payload["targets"]
    assert all(item["primary_strategy"] is None for item in payload["targets"])
    assert all(item["page"] for item in payload["targets"])
    assert all(isinstance(item["required"], bool) for item in payload["targets"])
    assert "html" not in payload
    assert "cookies" not in payload


class FakeFrame:
    url = "https://www.nfse.gov.br/EmissorNacional/Notas/Recebidas?code=secret"

    def evaluate(self, script):
        return [
            {
                "tag": "button",
                "role": "button",
                "type": "submit",
                "id": "btnFiltrar",
                "name": None,
                "placeholder": None,
                "aria_label": "Filtrar notas",
                "test_id": None,
                "text": "Filtrar",
            },
            {
                "tag": "a",
                "role": None,
                "type": None,
                "id": "contribuinte-009020873000130",
                "name": None,
                "placeholder": None,
                "aria_label": None,
                "test_id": None,
                "text": "Empresa Confidencial",
            },
        ]


class FakePage:
    frames = [FakeFrame()]


def test_safe_inventory_keeps_functional_controls_and_drops_sensitive_values(tmp_path) -> None:
    path = write_safe_runtime_inventory(
        FakePage(),
        tmp_path,
        observed_hosts=("www.nfse.gov.br",),
    )
    source = path.read_text(encoding="utf-8")
    payload = json.loads(source)

    assert payload["contains_page_values"] is False
    assert payload["contains_full_urls"] is False
    assert payload["observed_hosts"] == ["www.nfse.gov.br"]
    assert payload["elements"][0]["id"] == "btnFiltrar"
    assert payload["elements"][0]["functional_text"] == "Filtrar"
    assert "009020873000130" not in source
    assert "Empresa Confidencial" not in source
    assert "code=secret" not in source


def test_sanitizer_rejects_email_long_number_and_unrelated_text() -> None:
    assert sanitize_structural_value("pessoa@example.com") is None
    assert sanitize_structural_value("009020873000130") is None
    assert sanitize_structural_value("Empresa Confidencial", functional_text=True) is None

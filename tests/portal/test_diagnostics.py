import json

from app.portal.diagnostics import write_inspection_checklist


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

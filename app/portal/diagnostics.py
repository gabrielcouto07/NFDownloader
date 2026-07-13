"""Create a data-free checklist for accompanied selector discovery."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from app.portal.selectors import INSPECTION_TARGETS


def write_inspection_checklist(directory: Path) -> Path:
    """Write target metadata only; never serialize page content or session state."""
    directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = directory / f"inspection_checklist_{timestamp}.json"
    payload = {
        "created_at": timestamp,
        "contains_page_data": False,
        "targets": [
            {
                "name": target.name,
                "page": target.page,
                "purpose": target.purpose,
                "primary_strategy": None,
                "safe_fallback": None,
                "last_validated_on": None,
                "required": target.required,
            }
            for target in INSPECTION_TARGETS
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path

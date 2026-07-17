from datetime import date

import pytest

from app.domain.enums import DownloadFormat, NoteDirection
from app.domain.operation import QueryFilters


def filters(start: date, end: date) -> QueryFilters:
    return QueryFilters(
        direction=NoteDirection.RECEIVED,
        date_from=start,
        date_to=end,
        file_format=DownloadFormat.BOTH,
    )


def test_period_of_exactly_thirty_days_is_allowed() -> None:
    filters(date(2026, 7, 1), date(2026, 7, 30)).validate()


def test_period_above_thirty_days_is_blocked() -> None:
    with pytest.raises(ValueError, match="30 dias"):
        filters(date(2026, 7, 1), date(2026, 7, 31)).validate()


def test_inverted_period_is_blocked() -> None:
    with pytest.raises(ValueError, match="data inicial"):
        filters(date(2026, 7, 13), date(2026, 7, 1)).validate()

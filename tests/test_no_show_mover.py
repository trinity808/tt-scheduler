"""
Tests for app/no_show_mover.py.

Runs the real move against in-memory FakeWorksheets, so no Google
account is needed. All case data here is made up.

Run from the project root:
    python -m pytest tests/test_no_show_mover.py -v
"""

import pytest

from app.no_show_mover import find_matching_no_shows, move_case_to_no_shows
from tests.fakes import FakeWorksheet


ONGOING_HEADERS = ["Case ID", "Patient Name", "Date & Time", "Provider", "Comments"]
NO_SHOW_HEADERS = ["Case ID", "Patient Name", "Date & Time", "Provider", "Date Marked"]

MAY_4 = "May 4th, 2026 08:00 AM MST"
JUNE_1 = "June 1st, 2026 09:00 AM MST"


def ongoing_row(case_id, date_time=MAY_4, comment="no showed"):
    return [case_id, "Test Patient", date_time, "Dr. Doe", comment]


def no_show_row(case_id, date_time=MAY_4, marked="5/4/2026"):
    return [case_id, "Test Patient", date_time, "Dr. Doe", marked]


def tabs(ongoing_rows, no_show_rows=(), no_show_headers=NO_SHOW_HEADERS):
    ongoing = FakeWorksheet([ONGOING_HEADERS, *ongoing_rows])
    no_shows = FakeWorksheet([no_show_headers, *no_show_rows])
    return ongoing, no_shows


def case_ids(worksheet):
    return [row[0] for row in worksheet.get_all_values()[1:]]


# --- Moving ----------------------------------------------------------


def test_moves_the_case_and_fills_date_marked():
    ongoing, no_shows = tabs([ongoing_row("1001"), ongoing_row("1002", comment="showed")])

    row = move_case_to_no_shows(ongoing, no_shows, "1001", "5/4/2026")

    assert row == 2
    assert no_shows.get_all_values()[1] == [
        "1001", "Test Patient", MAY_4, "Dr. Doe", "5/4/2026",
    ]
    assert case_ids(ongoing) == ["1002"]


def test_comments_column_is_not_copied_when_no_shows_has_none():
    ongoing, no_shows = tabs([ongoing_row("1001")])
    move_case_to_no_shows(ongoing, no_shows, "1001", "5/4/2026")
    assert "no showed" not in no_shows.get_all_values()[1]


def test_new_no_show_goes_after_the_last_one():
    ongoing, no_shows = tabs([ongoing_row("1002")], [no_show_row("1001")])
    assert move_case_to_no_shows(ongoing, no_shows, "1002", "5/4/2026") == 3
    assert case_ids(no_shows) == ["1001", "1002"]


def test_adds_rows_when_the_tab_is_full():
    ongoing = FakeWorksheet([ONGOING_HEADERS, ongoing_row("1001")])
    no_shows = FakeWorksheet([NO_SHOW_HEADERS], row_count=1)
    assert move_case_to_no_shows(ongoing, no_shows, "1001", "5/4/2026") == 2
    assert no_shows.rows_added == 1


def test_case_id_with_spaces_still_matches():
    ongoing, no_shows = tabs([ongoing_row(" 1001 ")])
    move_case_to_no_shows(ongoing, no_shows, "1001", "5/4/2026")
    assert case_ids(ongoing) == []


# --- Rescheduled clients keep their Case ID ---------------------------


def test_second_no_show_on_a_new_date_gets_its_own_row():
    ongoing, no_shows = tabs([ongoing_row("1001", date_time=JUNE_1)], [no_show_row("1001")])

    row = move_case_to_no_shows(ongoing, no_shows, "1001", "6/1/2026")

    assert row == 3
    assert case_ids(no_shows) == ["1001", "1001"]
    assert no_shows.value(3, "Date & Time") == JUNE_1
    assert no_shows.value(3, "Date Marked") == "6/1/2026"
    assert case_ids(ongoing) == []


def test_interrupted_move_is_finished_without_a_second_row():
    # The case was written to No-Shows but not yet deleted from Ongoing.
    ongoing, no_shows = tabs([ongoing_row("1001")], [no_show_row("1001")])

    row = move_case_to_no_shows(ongoing, no_shows, "1001", "5/5/2026")

    assert row == 2
    assert case_ids(no_shows) == ["1001"]
    assert no_shows.value(2, "Date Marked") == "5/4/2026"  # left as it was
    assert case_ids(ongoing) == []


def test_find_matching_no_shows_needs_case_id_and_date():
    values = [NO_SHOW_HEADERS, no_show_row("1001"), no_show_row("1001", JUNE_1)]
    assert find_matching_no_shows(values, "1001", JUNE_1) == [3]
    assert find_matching_no_shows(values, "1001", "July 1st, 2026") == []
    assert find_matching_no_shows(values, "9999", MAY_4) == []


# --- Refusing, with nothing changed -----------------------------------


def test_case_not_in_ongoing_raises():
    ongoing, no_shows = tabs([ongoing_row("1001")])
    with pytest.raises(ValueError, match="not found"):
        move_case_to_no_shows(ongoing, no_shows, "9999", "5/4/2026")
    assert no_shows.writes == []


def test_case_in_ongoing_twice_raises_and_changes_nothing():
    ongoing, no_shows = tabs([ongoing_row("1001"), ongoing_row("1001")])
    with pytest.raises(ValueError, match="2 times"):
        move_case_to_no_shows(ongoing, no_shows, "1001", "5/4/2026")
    assert no_shows.writes == []
    assert case_ids(ongoing) == ["1001", "1001"]


@pytest.mark.parametrize("missing", ["Case ID", "Date & Time", "Date Marked"])
def test_missing_column_raises_and_changes_nothing(missing):
    headers = [h for h in NO_SHOW_HEADERS if h != missing]
    ongoing, no_shows = tabs([ongoing_row("1001")], no_show_headers=headers)
    with pytest.raises(ValueError, match=missing):
        move_case_to_no_shows(ongoing, no_shows, "1001", "5/4/2026")
    assert no_shows.writes == []
    assert case_ids(ongoing) == ["1001"]
    
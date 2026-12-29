"""
Tests for app/no_show_check.py.

Runs the real check against an in-memory FakeSpreadsheet, so no Google
account is needed. All case data here is made up.

Run from the project root:
    python -m pytest tests/test_no_show_check.py -v
"""

from datetime import date

from app.no_show_check import find_attendance, format_report, main, run_no_show_check
from tests.fakes import FakeSpreadsheet, FakeWorksheet


ONGOING_HEADERS = ["Case ID", "Patient Name", "Date & Time", "Comments"]
NO_SHOW_HEADERS = ["Case ID", "Patient Name", "Date & Time", "Date Marked"]

TODAY = date(2026, 5, 6)
MAY_4 = "May 4th, 2026 08:00 AM MST"   # two days ago
MAY_5 = "May 5th, 2026 08:00 AM MST"   # yesterday
MAY_6 = "May 6th, 2026 08:00 AM MST"   # today
MAY_9 = "May 9th, 2026 08:00 AM MST"   # coming up


def case(case_id, date_time, comment=""):
    return [case_id, "Test Patient", date_time, comment]


def sheet(ongoing_rows, no_show_headers=NO_SHOW_HEADERS, with_no_shows=True):
    tabs = {"Ongoing": FakeWorksheet([ONGOING_HEADERS, *ongoing_rows])}
    if with_no_shows:
        tabs["No-Shows"] = FakeWorksheet([no_show_headers])
    return FakeSpreadsheet(tabs)


def case_ids(worksheet):
    return [row[0] for row in worksheet.get_all_values()[1:]]


# --- Sorting the cases (nothing written) ----------------------------


def test_no_showed_is_listed_to_move():
    report = find_attendance([ONGOING_HEADERS, case("1001", MAY_5, "no showed")], TODAY)
    assert report.no_shows == [("1001", MAY_5)]
    assert report.not_marked == []


def test_showed_is_left_alone():
    report = find_attendance([ONGOING_HEADERS, case("1001", MAY_4, "showed")], TODAY)
    assert report.no_shows == []
    assert report.not_marked == []


def test_unmarked_case_is_flagged_once_a_day_has_passed():
    values = [ONGOING_HEADERS, case("1001", MAY_5), case("1002", MAY_4)]
    report = find_attendance(values, TODAY)
    assert report.not_marked == [("1001", date(2026, 5, 5)), ("1002", date(2026, 5, 4))]


def test_unmarked_case_today_or_later_is_not_flagged():
    values = [ONGOING_HEADERS, case("1001", MAY_6), case("1002", MAY_9)]
    report = find_attendance(values, TODAY)
    assert report.not_marked == []


def test_other_comment_lines_do_not_count_as_marked():
    values = [ONGOING_HEADERS, case("1001", MAY_4, "Provider: Dr. Doe")]
    assert find_attendance(values, TODAY).not_marked == [("1001", date(2026, 5, 4))]


def test_both_words_count_as_not_marked():
    values = [ONGOING_HEADERS, case("1001", MAY_4, "showed\nno showed")]
    report = find_attendance(values, TODAY)
    assert report.no_shows == []
    assert report.not_marked == [("1001", date(2026, 5, 4))]


def test_unreadable_exam_date_is_reported():
    values = [ONGOING_HEADERS, case("1001", "next Tuesday")]
    report = find_attendance(values, TODAY)
    assert report.not_marked == []
    assert report.unreadable[0][0] == "1001"


def test_rows_without_a_case_id_are_skipped():
    values = [ONGOING_HEADERS, case("", MAY_4, "no showed")]
    report = find_attendance(values, TODAY)
    assert report.no_shows == [] and report.not_marked == []


# --- Preview and live ------------------------------------------------


def test_preview_changes_nothing():
    spreadsheet = sheet([case("1001", MAY_5, "no showed")])
    report = run_no_show_check(spreadsheet, today=TODAY, dry_run=True)
    assert report.no_shows == [("1001", MAY_5)]
    assert report.moved == []
    assert case_ids(spreadsheet.worksheet("Ongoing")) == ["1001"]
    assert spreadsheet.worksheet("No-Shows").writes == []


def test_live_moves_no_shows_with_date_marked():
    spreadsheet = sheet([
        case("1001", MAY_5, "no showed"),
        case("1002", MAY_5, "showed"),
        case("1003", MAY_5, "No-Show"),
    ])
    report = run_no_show_check(spreadsheet, today=TODAY, dry_run=False)

    assert [c for c, _ in report.moved] == ["1001", "1003"]
    assert case_ids(spreadsheet.worksheet("Ongoing")) == ["1002"]
    no_shows = spreadsheet.worksheet("No-Shows")
    assert case_ids(no_shows) == ["1001", "1003"]
    assert no_shows.value(2, "Date Marked") == "05/06/2026"


def test_live_takes_and_releases_the_lock():
    calls = []

    def lock():
        calls.append("take")
        return lambda: calls.append("release")

    spreadsheet = sheet([case("1001", MAY_5, "no showed")])
    run_no_show_check(spreadsheet, today=TODAY, dry_run=False, lock=lock)
    assert calls == ["take", "release"]


def test_lock_is_not_taken_when_there_is_nothing_to_move():
    calls = []
    spreadsheet = sheet([case("1001", MAY_5, "showed")])
    run_no_show_check(spreadsheet, today=TODAY, dry_run=False, lock=lambda: calls.append(1))
    assert calls == []


def test_one_failed_move_does_not_stop_the_rest():
    spreadsheet = sheet([
        case("1001", MAY_5, "no showed"),
        case("1001", MAY_5, "no showed"),   # in Ongoing twice: refused
        case("1002", MAY_5, "no showed"),
    ])
    report = run_no_show_check(spreadsheet, today=TODAY, dry_run=False)
    assert [c for c, _ in report.moved] == ["1002"]
    assert {c for c, _ in report.failed} == {"1001"}


def test_missing_no_shows_tab_stops_the_run_and_changes_nothing():
    spreadsheet = sheet([case("1001", MAY_5, "no showed")], with_no_shows=False)
    report = run_no_show_check(spreadsheet, today=TODAY, dry_run=False)
    assert "no 'No-Shows' tab" in report.problem
    assert report.moved == []
    assert case_ids(spreadsheet.worksheet("Ongoing")) == ["1001"]


def test_no_shows_tab_missing_a_column_stops_the_run():
    spreadsheet = sheet(
        [case("1001", MAY_5, "no showed")],
        no_show_headers=["Case ID", "Date & Time"],
    )
    report = run_no_show_check(spreadsheet, today=TODAY, dry_run=False)
    assert "Date Marked" in report.problem
    assert case_ids(spreadsheet.worksheet("Ongoing")) == ["1001"]


# --- Report and command line ------------------------------------------


def test_preview_report_lists_cases_and_says_how_to_go_live():
    spreadsheet = sheet([case("1001", MAY_5, "no showed"), case("1002", MAY_4)])
    text = format_report(run_no_show_check(spreadsheet, today=TODAY), dry_run=True)
    assert "preview, nothing changed" in text
    assert "1001" in text and "1002" in text
    assert "--live" in text


def test_command_line_previews_by_default(capsys):
    spreadsheet = sheet([case("1001", MAY_5, "no showed")])
    report = main([], spreadsheet=spreadsheet, today=TODAY)
    assert report.moved == []
    assert case_ids(spreadsheet.worksheet("Ongoing")) == ["1001"]
    assert "preview" in capsys.readouterr().out
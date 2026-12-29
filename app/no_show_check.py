"""
The no-show check: reads OA's attendance words in the Ongoing tab and
moves no-shows to the No-Shows tab.

OA types "showed" or "no showed" in a case's comment, the same day as
the exam (see comment_parser.py). For each case in Ongoing this check:

  - "no showed": moves the case to No-Shows, with Date Marked set to
    the day the check ran (see no_show_mover.py).
  - "showed": leaves it alone. The case stays in Ongoing until its
    report screenshot moves it to Finished.
  - nothing yet: fine until the exam is over. Once a full day has
    passed since the exam date (NOT_MARKED_AFTER_DAYS), it is listed
    as "not marked" so OA can check it. A case with no attendance word
    is never treated as "showed".

It only reports cases that are not marked. It doesn't highlight them:
the sweep owns the Comments cell's highlight and clears it whenever the
comment parses cleanly, so a highlight from here would be wiped.

Days are counted in Arizona time, where the exams are.

Run it after the comment sweep and before reminders, so a no-show is
out of Ongoing before a reminder could go out for it.

Run from the command line:
    python -m app.no_show_check          preview, changes nothing
    python -m app.no_show_check --live   move no-shows for real

A live run takes pricing.lock, the same lock the screenshot matcher and
the manual Finished move use, since all three move rows out of Ongoing.
If another run holds it, this run says so and changes nothing. Previews
take no lock.
"""

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from gspread.exceptions import WorksheetNotFound

from app.comment_parser import NO_SHOW, parse_comment
from app.exam_date import parse_exam_date
from app.no_show_mover import (
    NO_SHOWS_TAB,
    REQUIRED_COLUMNS,
    move_case_to_no_shows,
)

ONGOING_TAB = "Ongoing"
ARIZONA = ZoneInfo("America/Phoenix")
NOT_MARKED_AFTER_DAYS = 1
LOCK_FILE = "pricing.lock"
ONGOING_COLUMNS = ("Case ID", "Date & Time", "Comments")


@dataclass
class NoShowReport:
    no_shows: list = field(default_factory=list)      # (case_id, date_time)
    not_marked: list = field(default_factory=list)    # (case_id, exam_date)
    unreadable: list = field(default_factory=list)    # (case_id, reason)
    moved: list = field(default_factory=list)         # (case_id, no_shows_row)
    failed: list = field(default_factory=list)        # (case_id, reason)
    problem: str = None                               # stops the run, if set


def arizona_today():
    """Today's date in Arizona."""
    return datetime.now(ARIZONA).date()


def find_attendance(ongoing_values, today):
    """
    Reads the Ongoing tab's values (header row first) and sorts the cases
    into no-shows, not marked, and dates that can't be read. Changes nothing.
    Raises ValueError if a needed column is missing.
    """
    report = NoShowReport()
    if not ongoing_values:
        return report
    headers = ongoing_values[0]
    missing = [column for column in ONGOING_COLUMNS if column not in headers]
    if missing:
        raise ValueError(f"The {ONGOING_TAB} tab is missing these columns: {', '.join(missing)}")

    cutoff = today - timedelta(days=NOT_MARKED_AFTER_DAYS)
    for row in ongoing_values[1:]:
        case = dict(zip(headers, row))
        case_id = case["Case ID"].strip()
        if not case_id:
            continue  # spare rows, such as OA's comment template

        attendance = parse_comment(case["Comments"]).attendance
        if attendance == NO_SHOW:
            report.no_shows.append((case_id, case["Date & Time"].strip()))
        elif attendance is None:
            try:
                exam_date = parse_exam_date(case["Date & Time"])
            except ValueError as error:
                report.unreadable.append((case_id, str(error)))
                continue
            if exam_date <= cutoff:
                report.not_marked.append((case_id, exam_date))
    return report


def run_no_show_check(spreadsheet, today=None, dry_run=True, lock=None):
    """
    Runs the check against the spreadsheet and returns a NoShowReport.
    With dry_run (the default here too), nothing is written. Otherwise each
    no-show is moved, one at a time; a case that can't be moved is recorded
    in failed and the rest still go through. `lock` is a callable that takes
    the lock and returns a release function, for live runs; tests leave it out.
    """
    today = today or arizona_today()
    ongoing = spreadsheet.worksheet(ONGOING_TAB)
    report = find_attendance(ongoing.get_all_values(), today)

    try:
        no_shows_ws = spreadsheet.worksheet(NO_SHOWS_TAB)
    except WorksheetNotFound:
        no_shows_ws = None
        report.problem = (
            f"There is no '{NO_SHOWS_TAB}' tab. Create one with at least these "
            f"columns: {', '.join(REQUIRED_COLUMNS)}."
        )
    else:
        headers = (no_shows_ws.get_all_values() or [[]])[0]
        missing = [column for column in REQUIRED_COLUMNS if column not in headers]
        if missing:
            report.problem = (
                f"The '{NO_SHOWS_TAB}' tab is missing these columns: {', '.join(missing)}."
            )

    if dry_run or report.problem or not report.no_shows:
        return report

    release = lock() if lock else None
    try:
        date_marked = today.strftime("%m/%d/%Y")
        for case_id, _ in report.no_shows:
            try:
                row = move_case_to_no_shows(ongoing, no_shows_ws, case_id, date_marked)
                report.moved.append((case_id, row))
            except ValueError as error:
                report.failed.append((case_id, str(error)))
    finally:
        if release:
            release()
    return report


def format_report(report, dry_run):
    """The report as text for the console."""
    lines = [f"No-show check ({'preview, nothing changed' if dry_run else 'live'})", ""]
    if report.problem:
        lines += [f"Stopped: {report.problem}", ""]

    if dry_run or report.problem:
        lines.append(f"No-shows to move to {NO_SHOWS_TAB}: {len(report.no_shows)}")
        lines += [f"  {case_id}  ({date_time})" for case_id, date_time in report.no_shows]
    else:
        lines.append(f"Moved to {NO_SHOWS_TAB}: {len(report.moved)}")
        lines += [f"  {case_id}  -> row {row}" for case_id, row in report.moved]
        if report.failed:
            lines.append(f"Could not move: {len(report.failed)}")
            lines += [f"  {case_id}: {reason}" for case_id, reason in report.failed]

    lines.append(f"Not marked a day after the exam: {len(report.not_marked)}")
    lines += [f"  {case_id}  (exam {d:%m/%d/%Y})" for case_id, d in report.not_marked]
    if report.unreadable:
        lines.append(f"Exam date can't be read: {len(report.unreadable)}")
        lines += [f"  {case_id}: {reason}" for case_id, reason in report.unreadable]

    if dry_run and report.no_shows and not report.problem:
        lines += ["", "To move them for real, run: python -m app.no_show_check --live"]
    return "\n".join(lines)


def _take_pricing_lock():
    from app.config_loader import load_config
    from app.run_lock import acquire, minutes_from_config, release

    try:
        settings = load_config()
    except Exception as error:
        settings = {}
        print(f"Warning: Could not read config/settings.json ({error}). Using default lock timeout.")
    minutes, problem = minutes_from_config(settings)
    if problem:
        print(f"Warning: {problem}")
    held = acquire(LOCK_FILE, "no-show-check-live", minutes * 60)
    return lambda: release(held)


def main(argv=None, spreadsheet=None, today=None):
    """Command line entry point. Previews unless --live is given."""
    parser = argparse.ArgumentParser(
        description="Move cases marked 'no showed' from Ongoing to No-Shows. Previews by default."
    )
    parser.add_argument(
        "--live", action="store_true",
        help="Actually move no-shows. Without this, nothing is changed.",
    )
    args = parser.parse_args(argv)
    dry_run = not args.live

    if spreadsheet is None:
        from app.sheet_client import get_client
        spreadsheet = get_client()

    from app.run_lock import LockHeld
    try:
        report = run_no_show_check(
            spreadsheet, today=today, dry_run=dry_run,
            lock=None if dry_run else _take_pricing_lock,
        )
    except LockHeld as error:
        print(f"No-show check skipped: another operation holds the lock ({error}).")
        return None
    print(format_report(report, dry_run))
    return report


if __name__ == "__main__":
    main()
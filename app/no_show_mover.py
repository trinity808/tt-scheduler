"""
Google Sheets client — moving a no-show case from Ongoing to No-Shows.

OA marks a no-show by typing "no showed" in the case's comment (see
comment_parser.py). Dr. Shelton asked for every no-show to be kept in
one place, its own tab, so a monthly list can be pulled from it. This
module does the move; deciding which cases to move is the job of the
no-show check that calls it.

Like sheet_case_mover.py, it isn't a literal copy: each No-Shows column
takes the Ongoing value with the same header name, or a value from
extra_fields, or is left blank. "Date Marked" is filled in by the
caller, so the monthly list can be filtered by it.

A rescheduled client keeps the same Case ID (per Dr. Shelton), so the
same case can no-show more than once, on different dates. Each missed
appointment is its own row. So a case already in No-Shows is not by
itself a duplicate: a row is only treated as the same no-show when both
its Case ID and its Date & Time match. The No-Shows tab therefore needs
"Case ID", "Date & Time" and "Date Marked" columns.

The order is the same as the Finished move, write first and delete
second, so a failure in between leaves the case in both tabs rather
than in neither. Running the move again then finds the matching
No-Shows row, adds no second one, and only deletes the case from
Ongoing.
"""

import logging

from gspread.utils import rowcol_to_a1

from app.sheet_case_mover import build_finished_row, find_target_row

logger = logging.getLogger(__name__)

NO_SHOWS_TAB = "No-Shows"
CASE_ID_COLUMN = "Case ID"
DATE_TIME_COLUMN = "Date & Time"
DATE_MARKED_COLUMN = "Date Marked"
REQUIRED_COLUMNS = (CASE_ID_COLUMN, DATE_TIME_COLUMN, DATE_MARKED_COLUMN)


def _rows_with(all_values, matches):
    """Row numbers (header row first) of the rows for which matches(row_dict) is true."""
    headers = all_values[0]
    found = []
    for row_number, row in enumerate(all_values[1:], start=2):
        row_dict = dict(zip(headers, [cell.strip() for cell in row]))
        if matches(row_dict):
            found.append(row_number)
    return found


def find_matching_no_shows(no_show_values, case_id, date_time):
    """
    Row numbers in the No-Shows tab for this exact no-show: the same Case ID
    and the same Date & Time, ignoring surrounding spaces. An earlier no-show
    for the same case, on another date, doesn't count.
    """
    wanted_id, wanted_time = str(case_id).strip(), str(date_time).strip()
    return _rows_with(
        no_show_values,
        lambda r: r.get(CASE_ID_COLUMN) == wanted_id
        and r.get(DATE_TIME_COLUMN) == wanted_time,
    )


def move_case_to_no_shows(ongoing_ws, no_shows_ws, case_id, date_marked):
    """
    Moves a case's row from Ongoing to No-Shows:
      1. Find the case in Ongoing (exactly one row).
      2. Build the No-Shows row, with Date Marked set to date_marked.
      3. Write it to the first empty row after the last case.
      4. Delete the case from Ongoing.

    If the same no-show (same Case ID and Date & Time) is already in No-Shows,
    from an earlier move that was interrupted, no second row is written and
    the case is only deleted from Ongoing.

    Returns the row number the no-show is on in No-Shows.
    Raises ValueError, having changed nothing, if the case isn't in Ongoing,
    is in Ongoing more than once, or the No-Shows tab is missing a needed
    column.
    """
    ongoing_values = ongoing_ws.get_all_values()
    if not ongoing_values or CASE_ID_COLUMN not in ongoing_values[0]:
        raise ValueError(f"'{CASE_ID_COLUMN}' not found in the Ongoing tab's headers")

    wanted = str(case_id).strip()
    ongoing_rows = _rows_with(ongoing_values, lambda r: r.get(CASE_ID_COLUMN) == wanted)
    if not ongoing_rows:
        raise ValueError(f"Case ID {wanted} not found in the Ongoing tab")
    if len(ongoing_rows) > 1:
        raise ValueError(
            f"Case ID {wanted} is in Ongoing {len(ongoing_rows)} times "
            f"(rows {', '.join(str(r) for r in ongoing_rows)}), so it can't be "
            "moved safely. Remove the extra rows first."
        )
    ongoing_row_number = ongoing_rows[0]
    ongoing_row = dict(zip(ongoing_values[0], ongoing_values[ongoing_row_number - 1]))

    no_show_values = no_shows_ws.get_all_values()
    if not no_show_values:
        raise ValueError(f"The {NO_SHOWS_TAB} tab has no header row")
    headers = no_show_values[0]
    missing = [column for column in REQUIRED_COLUMNS if column not in headers]
    if missing:
        raise ValueError(
            f"The {NO_SHOWS_TAB} tab is missing these columns: {', '.join(missing)}"
        )

    new_row = build_finished_row(ongoing_row, headers, {DATE_MARKED_COLUMN: date_marked})

    existing = find_matching_no_shows(
        no_show_values, wanted, ongoing_row.get(DATE_TIME_COLUMN, "")
    )
    if existing:
        logger.warning(
            "Case ID %s was already in %s for the same date (row %s), so no row "
            "was added. Its move was completed by removing it from Ongoing.",
            wanted, NO_SHOWS_TAB, existing[0],
        )
        ongoing_ws.delete_rows(ongoing_row_number)
        return existing[0]

    target_row = find_target_row(no_show_values, CASE_ID_COLUMN)
    if target_row > no_shows_ws.row_count:
        no_shows_ws.add_rows(target_row - no_shows_ws.row_count)

    start = rowcol_to_a1(target_row, 1)
    end = rowcol_to_a1(target_row, len(headers))
    no_shows_ws.update(range_name=f"{start}:{end}", values=[new_row])

    ongoing_ws.delete_rows(ongoing_row_number)
    return target_row
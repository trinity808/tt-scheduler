"""
Reads what the reminders need from the tracking sheet, and writes nothing.

Three tabs, each read once with a single call (the same reasoning as the sweep:
Google's per-minute request limit, which a call per case would hit quickly):

  Ongoing         the open cases. For each: Case ID, Date & Time (the exam date is
                  read from it, see exam_date.py), Provider (the name, for the
                  greeting), and Provider Email, which the sweep fills in from the
                  Contacts tab. Rows with no Case ID are skipped, as in the sweep.
  Finished        the cases whose report is in. A case listed here gets no
                  reminders at all, since "in Finished" is what "report submitted"
                  means.
  Reminders Sent  one row per reminder already sent, with at least the columns
                  Case ID and Reminder (the key, such as DAY_5, in any capitals). A
                  name that isn't one of the reminders is noted, not guessed at. It is how a second
                  run the same day knows not to send again. A missing tab just
                  means nothing has been sent yet. Later runs that send create it.

Columns are found by header name, ignoring capitals and extra spaces, so the
column order doesn't matter. A tab that is missing a column the reminders can't
do without raises ValueError saying which, because guessing is worse than
stopping: a log that can't be read could mean sending the same reminder twice,
and a Finished tab that can't be read could mean nagging someone whose report is
in. A missing Ongoing tab raises WorksheetNotFound, as it does for the sweep,
and so does a missing Finished tab, for the same reason. Network and API errors
are not caught, so a run that can't reach Google fails visibly.

The provider's address is carried on each Case so it can be sent to, but it is
kept out of repr() so it can't end up in a log line or a failed test's output.
"""

from dataclasses import dataclass, field
from datetime import datetime

from gspread.exceptions import WorksheetNotFound

from app.reminder_rules import BY_KEY, OVERDUE_KEYS


ONGOING_TAB = "Ongoing"
FINISHED_TAB = "Finished"
SENT_TAB = "Reminders Sent"

CASE_ID = "Case ID"
DATE_TIME = "Date & Time"
PROVIDER = "Provider"
PROVIDER_EMAIL = "Provider Email"   # the same header the sweep fills (contacts_tab.py)
SENT_REMINDER = "Reminder"

SENT_HEADERS = [CASE_ID, SENT_REMINDER, "Recipient", "Sent On", "Sent At"]
SENT_ON = SENT_HEADERS[3]

# How a Sent On cell may read back. The log writes 2026-11-30, and Google Sheets may show
# a date it recognised in its own style, so both are understood.
SENT_ON_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%B %d, %Y", "%b %d, %Y", "%Y/%m/%d")


@dataclass
class Case:
    case_id: str
    row_number: int
    date_time_text: str
    provider_name: str
    provider_email: str = field(repr=False)


@dataclass
class ReminderData:
    cases: list = field(default_factory=list)       # open cases, in sheet order
    finished_ids: set = field(default_factory=set)  # Case IDs in the Finished tab
    sent: set = field(default_factory=set)          # (Case ID, reminder key) already sent
    overdue_log: dict = field(default_factory=dict)  # Case ID -> [(key, date or None)], overdue notices sent
    log_found: bool = True                          # False if there is no Reminders Sent tab
    notes: list = field(default_factory=list)       # things worth saying about the sheet itself


def _normal(header):
    return " ".join(str(header).split()).casefold()


def _find_columns(headers, wanted):
    """{name: index} for each wanted header that exists (first one wins)."""
    positions = {}
    for index, header in enumerate(headers):
        positions.setdefault(_normal(header), index)
    return {name: positions[_normal(name)] for name in wanted if _normal(name) in positions}


def _cell(row, index):
    return row[index].strip() if index is not None and index < len(row) else ""


def _require(tab_name, headers, needed, consequence):
    columns = _find_columns(headers, needed)
    missing = [name for name in needed if name not in columns]
    if missing:
        names = ", ".join(f"'{name}'" for name in missing)
        raise ValueError(f"The {tab_name} tab has no {names} column, {consequence}")
    return columns


def tab_is_blank(rows):
    """
    Whether a tab has nothing in it. Google gives a blank tab back as [[]], one empty row,
    where an in-memory fake says []; a tab someone cleared can also come back as a row of
    empty cells. All of those are blank. A tab with a blank first row but data below it is not.
    """
    return not any(str(cell).strip() for row in rows for cell in row)


def parse_sent_on(text):
    """The date in a Sent On cell, or None if it is empty or isn't a date."""
    text = (text or "").strip()
    for pattern in SENT_ON_FORMATS:
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None


def _read_ongoing(worksheet, data):
    rows = worksheet.get_all_values()
    if tab_is_blank(rows):
        raise ValueError("The Ongoing tab is empty: it has no header row")
    columns = _require(
        ONGOING_TAB,
        rows[0],
        [CASE_ID, DATE_TIME, PROVIDER_EMAIL],
        "so the reminders can't tell who to remind and when. Add it (the sweep "
        "fills Provider Email from the Contacts tab)",
    )
    provider_index = _find_columns(rows[0], [PROVIDER]).get(PROVIDER)

    seen = set()
    for row_number, row in enumerate(rows[1:], start=2):
        case_id = _cell(row, columns[CASE_ID])
        if not case_id:
            continue
        if case_id in seen:
            data.notes.append(
                f"Case {case_id} is listed more than once in Ongoing (row {row_number}). "
                "Only its first row is used."
            )
            continue
        seen.add(case_id)
        data.cases.append(
            Case(
                case_id=case_id,
                row_number=row_number,
                date_time_text=_cell(row, columns[DATE_TIME]),
                provider_name=_cell(row, provider_index),
                provider_email=_cell(row, columns[PROVIDER_EMAIL]),
            )
        )


def _read_finished(worksheet, data):
    rows = worksheet.get_all_values()
    if tab_is_blank(rows):
        return  # nothing finished yet
    columns = _require(
        FINISHED_TAB, rows[0], [CASE_ID],
        "so the reminders can't tell which reports are in",
    )
    for row in rows[1:]:
        case_id = _cell(row, columns[CASE_ID])
        if case_id:
            data.finished_ids.add(case_id)


def _read_sent(spreadsheet, data):
    try:
        worksheet = spreadsheet.worksheet(SENT_TAB)
    except WorksheetNotFound:
        data.log_found = False
        return
    rows = worksheet.get_all_values()
    if tab_is_blank(rows):
        return  # nothing sent yet
    columns = _require(
        SENT_TAB, rows[0], [CASE_ID, SENT_REMINDER],
        "so the reminders can't tell what was already sent. Row 1 of the tab needs "
        "the headers Case ID and Reminder",
    )
    sent_on_index = _find_columns(rows[0], [SENT_ON]).get(SENT_ON)
    for row_number, row in enumerate(rows[1:], start=2):
        case_id = _cell(row, columns[CASE_ID])
        written = _cell(row, columns[SENT_REMINDER])
        if not case_id or not written:
            continue
        key = written.upper()  # people type these by hand: Day_5 means DAY_5
        if key not in BY_KEY:
            # Ignoring it would quietly allow a second send, so say so.
            data.notes.append(
                f"Reminders Sent, row {row_number}: '{written}' isn't a reminder name, so it "
                f"is ignored. Use one of {', '.join(BY_KEY)}."
            )
            continue
        data.sent.add((case_id, key))
        if key in OVERDUE_KEYS:
            # Repeat notices are counted from the date of the last one, so the date is kept.
            data.overdue_log.setdefault(case_id, []).append(
                (key, parse_sent_on(_cell(row, sent_on_index)))
            )


def read_reminder_data(spreadsheet):
    """
    Everything the reminders need, read from `spreadsheet` (anything with a
    worksheet(name) method). Raises ValueError for a tab missing a column it
    needs, and WorksheetNotFound for a missing Ongoing or Finished tab.
    """
    data = ReminderData()
    _read_ongoing(spreadsheet.worksheet(ONGOING_TAB), data)
    _read_finished(spreadsheet.worksheet(FINISHED_TAB), data)
    _read_sent(spreadsheet, data)
    return data
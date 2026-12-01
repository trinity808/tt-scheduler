"""
A worksheet that answers the way Google does for a tab with nothing in it.

The shared FakeWorksheet (tests/fakes.py) returns [] for a blank tab. The real Sheets, read
through gspread 6.2.1, returns [[]]: one empty row. A live check against the sandbox found
this, after code written against the fake had treated [] as the only way a tab could be
empty. Use this class wherever a test needs a blank tab, or a tab the code has just created.

Not collected by pytest, since the filename doesn't start with test_.
"""

import re

from tests.fakes import FakeWorksheet

ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def _as_google_shows(value):
    """A typed 2026-11-30 becomes a date, which Google shows in the sheet's own format, 11/30/2026."""
    found = ISO_DATE.match(str(value))
    return f"{int(found[2])}/{int(found[3])}/{found[1]}" if found else value


class GoogleLikeWorksheet(FakeWorksheet):
    def get_all_values(self):
        return super().get_all_values() or [[]]

    def update(self, range_name, values, raw=True):
        """gspread 6 stores values as given (raw=True). With raw=False, as when a person types, dates are converted."""
        if not raw:
            values = [[_as_google_shows(v) for v in row] for row in values]
        super().update(range_name, values)
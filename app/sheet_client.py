"""
Google Sheets client — connection, column mapping, case lookup,
field updates, and service pricing.

Design notes:
- Column lookups use header names rather than hardcoded positions,
  since the spreadsheet layout may change.
- find_case_row() loads the entire worksheet in one API call
  and searches in memory to reduce Google Sheets API requests.
- update_case_field() updates a single field without modifying
  other columns in the row.
- load_service_prices() reads service codes and their prices
  from the Services tab.
- calculate_service_price() extracts all service codes from
  Services Requested and calculates their combined price.
- Missing service prices are reported rather than calculating
  an incomplete total.
- Price updates are handled separately by
  app/update_service_prices.py, which uses these helpers.
"""

import os
import re
from decimal import Decimal, InvalidOperation
from app.services_cell import parse_services_cell
from dotenv import load_dotenv
import gspread

load_dotenv()

SHEET_ID = os.getenv("GOOGLE_SHEETS_ID")
SERVICE_ACCOUNT_FILE = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE")


def get_client(spreadsheet_id=None):
    """
    Open a Google spreadsheet using the shared service account.

    Defaults to the original scheduling spreadsheet unless
    a different spreadsheet ID is explicitly provided.
    """
    target_sheet_id = (
        SHEET_ID if spreadsheet_id is None else spreadsheet_id
    )

    if not target_sheet_id or not target_sheet_id.strip():
        raise ValueError(
            "Google spreadsheet ID is not configured"
        )

    if not SERVICE_ACCOUNT_FILE or not SERVICE_ACCOUNT_FILE.strip():
        raise ValueError(
            "Missing required environment variable: "
            "GOOGLE_SERVICE_ACCOUNT_FILE"
        )

    gc = gspread.service_account(
        filename=SERVICE_ACCOUNT_FILE
    )

    return gc.open_by_key(target_sheet_id.strip())

def get_header_map(worksheet):
    """
    Maps each header name (row 1) to its 1-indexed column number,
    matching gspread's own indexing convention for update calls.
    """
    headers = worksheet.row_values(1)
    return {name: idx + 1 for idx, name in enumerate(headers)}


def find_case_row(worksheet, case_id, case_id_column="Case ID"):
    """
    Searches the tab for a row matching case_id.

    Returns (row_number, row_dict) if found, else None.
    row_number is the real sheet row (header row already accounted
    for), so it can be passed straight into update_case_field().
    """
    header_map = get_header_map(worksheet)
    if case_id_column not in header_map:
        raise ValueError(
            f"'{case_id_column}' not found in headers: {list(header_map.keys())}"
        )

    case_id_col_idx = header_map[case_id_column] - 1  # 0-indexed for list access

    all_values = worksheet.get_all_values()
    headers = all_values[0]

    for row_number, row in enumerate(all_values[1:], start=2):
        if row[case_id_col_idx] == str(case_id):
            return row_number, dict(zip(headers, row))

    return None


def update_case_field(worksheet, row_number, field_name, value):
    """
    Updates a single field on a known row without touching the rest
    of the row.
    """
    header_map = get_header_map(worksheet)
    if field_name not in header_map:
        raise ValueError(
            f"'{field_name}' not found in headers: {list(header_map.keys())}"
        )

    worksheet.update_cell(row_number, header_map[field_name], value)

def load_service_prices(services_worksheet):
    """
    Load service prices and collect configuration problems.

    Returns (prices, problems).
    Invalid or missing prices are excluded from the price dictionary.
    """
    rows = services_worksheet.get_all_values()
    prices = {}
    problems = []

    if not rows:
        return prices, ["Services tab is empty"]

    headers = [str(h).strip() for h in rows[0]]

    for required in ("Code", "Price"):
        if headers.count(required) != 1:
            problems.append(
                f"Services tab must have exactly one '{required}' header"
            )

    if problems:
        return prices, problems

    code_idx = headers.index("Code")
    price_idx = headers.index("Price")
    seen_codes = set()

    for row_number, row in enumerate(rows[1:], start=2):
        code = (
            row[code_idx].strip().upper()
            if code_idx < len(row) else ""
        )
        raw_price = (
            row[price_idx].strip()
            if price_idx < len(row) else ""
        )

        if not code:
            continue

        if code in seen_codes:
            prices.pop(code, None)
            problems.append(
                f"Row {row_number}: Duplicate service code {code}"
            )
            continue

        seen_codes.add(code)

        if not raw_price:
            problems.append(
                f"Row {row_number}: Missing price for {code}"
            )
            continue

        try:
            price = Decimal(
                raw_price.replace("$", "").replace(",", "")
            )
        except InvalidOperation:
            problems.append(
                f"Row {row_number}: Invalid price for {code}: {raw_price}"
            )
            continue

        if not price.is_finite() or price < 0:
            problems.append(
                f"Row {row_number}: Invalid price for {code}: {raw_price}"
            )
            continue

        prices[code] = price

    return prices, problems


def calculate_service_price(services_requested, prices):
    """
    Calculate the total price of every service in Services Requested.

    Uses the shared services-cell parser so numbered lines, unnumbered
    lines, descriptions, and added/changed markers are handled
    consistently with the Comments sweep.

    Refuses to calculate an incomplete total when a service line
    cannot be parsed or its price is missing.
    """
    parsed = parse_services_cell(services_requested)

    if parsed.problems:
        raise ValueError(
            "Invalid service lines: " + "; ".join(parsed.problems)
        )

    service_codes = parsed.codes()

    if not service_codes:
        raise ValueError(
            "No service codes found in Services Requested"
        )

    total = Decimal("0")
    missing_codes = []

    for code in service_codes:
        code = code.upper()

        if code not in prices:
            missing_codes.append(code)
        else:
            total += prices[code]

    if missing_codes:
        raise ValueError(
            "Missing prices for: " + ", ".join(
                dict.fromkeys(missing_codes)
            )
        )

    return total

if __name__ == "__main__":
    sh = get_client()
    ongoing = sh.worksheet("Ongoing")

    # Quick manual check — swap in a real Case ID from your sandbox sheet
    test_case_id = input("Case ID to look up: ").strip()

    result = find_case_row(ongoing, test_case_id)
    if result is None:
        print(f"No row found for Case ID {test_case_id}")
    else:
        row_number, row_data = result
        print(f"Found at row {row_number}: {row_data}")

        field = input("Field to update (blank to skip): ").strip()
        if field:
            new_value = input(f"New value for '{field}': ").strip()
            update_case_field(ongoing, row_number, field, new_value)
            print("Updated.")
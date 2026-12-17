
"""Calculate daily billing totals from Dropbox PDF filenames."""

import logging
import os
import re
import gspread
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv
from dropbox.files import FileMetadata

from apis.dropbox_api import get_dropbox_client
from app.sheet_client import get_client

load_dotenv()

logger = logging.getLogger(__name__)

BILLING_FILENAME_PATTERN = re.compile(
    r"^(?P<date>\d{1,2}\.\d{1,2}\.\d{4})"
    r"\s+(?P<content>.+?)\.pdf$",
    re.IGNORECASE,
)

BILLING_AMOUNT_PATTERN = re.compile(
    r"^\$?(?P<amount>(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2})$"
)



def parse_billing_filename(filename):
    """Extract the billing date, amount, or unresolved comment."""
    filename = Path(filename).name
    match = BILLING_FILENAME_PATTERN.fullmatch(filename)

    if not match:
        raise ValueError(f"Invalid billing filename: {filename}")

    billing_date = datetime.strptime(
        match.group("date"), "%m.%d.%Y"
    ).date()

    content = match.group("content").strip()

    # Remove the optional Billing prefix.
    content = re.sub(
        r"^Billing(?:\s+|$)",
        "",
        content,
        flags=re.IGNORECASE,
    ).strip()

    # Handle filenames containing only the date and Billing.
    if not content:
        return billing_date, None, "Billing"

    amount_match = BILLING_AMOUNT_PATTERN.fullmatch(content)

    if amount_match:
        amount = Decimal(
            amount_match.group("amount").replace(",", "")
        )
        return billing_date, amount, None

    # Reject malformed numeric amounts instead of treating
    # them as ordinary comments.
    if re.fullmatch(r"[\d$.,+\-\s]+", content):
        raise ValueError(
            f"Invalid billing amount: {filename}"
        )

    return billing_date, None, content



def list_billing_pdfs(dbx, folder):
    """Yield PDF filenames recursively, including paginated results."""
    result = dbx.files_list_folder(
        folder,
        recursive=True,
    )

    while True:
        for entry in result.entries:
            if isinstance(entry, FileMetadata):
                if entry.name.lower().endswith(".pdf"):
                    yield entry.name

        if not result.has_more:
            break

        result = dbx.files_list_folder_continue(result.cursor)



def calculate_billing_totals():
    """Combine billing amounts and comments from both doctors."""
    dbx = get_dropbox_client()

    folders = [
        os.environ["DROPBOX_BILLING_SHELTON_FOLDER"],
        os.environ["DROPBOX_BILLING_NGUYEN_FOLDER"],
    ]

    totals = defaultdict(lambda: Decimal("0.00"))
    comments = defaultdict(list)
    invalid_files = []

    for folder in folders:
        logger.info("Reading billing folder: %s", folder)

        for filename in list_billing_pdfs(dbx, folder):
            try:
                billing_date, amount, comment = (
                    parse_billing_filename(filename)
                )

            except ValueError:
                invalid_files.append((folder, filename))
                logger.warning(
                    "Invalid billing filename: %s/%s",
                    folder,
                    filename,
                )
                continue

            if amount is not None:
                totals[billing_date] += amount

            if comment:
                if comment not in comments[billing_date]:
                    comments[billing_date].append(comment)

    if invalid_files:
        raise ValueError(
            f"{len(invalid_files)} billing PDF(s) could not "
            "be parsed. Billing summary was not updated."
        )

    return (
        dict(sorted(totals.items())),
        dict(sorted(comments.items())),
    )




def update_billing_sheet(totals, comments, dry_run=True):
    """Update billing amounts and preserve unresolved comments."""

    billing_id = os.environ["BILLING_GOOGLE_SHEETS_ID"]
    original_id = os.environ["GOOGLE_SHEETS_ID"]
    worksheet_name = os.environ["BILLING_WORKSHEET_NAME"]

    if not billing_id.strip() or billing_id == original_id:
        raise ValueError(
            "Billing spreadsheet must be different from "
            "the original scheduling spreadsheet."
        )

    spreadsheet = get_client(spreadsheet_id=billing_id)
    worksheet = spreadsheet.worksheet(worksheet_name)

    rows = worksheet.get_all_values()

    if not rows:
        raise ValueError("Billing worksheet has no headers.")

    headers = [header.strip().lower() for header in rows[0]]

    for required in ("date", "total price", "unresolved"):
        if headers.count(required) != 1:
            raise ValueError(
                f"Expected exactly one '{required}' header."
            )

    date_col = headers.index("date") + 1
    price_col = headers.index("total price") + 1
    comment_col = headers.index("unresolved") + 1

    existing_dates = {}

    for row_number, row in enumerate(rows[1:], start=2):

        if len(row) < date_col:
            continue

        raw_date = row[date_col - 1].strip()

        if not raw_date:
            continue

        billing_date = None

        for date_format in (
            "%m/%d/%Y",
            "%m.%d.%Y",
            "%Y-%m-%d",
        ):
            try:
                billing_date = datetime.strptime(
                    raw_date, date_format
                ).date()
                break
            except ValueError:
                continue

        if billing_date is None:
            logger.warning(
                "Skipping invalid date in billing row %s: %s",
                row_number,
                raw_date,
            )
            continue

        if billing_date in existing_dates:
            raise ValueError(
                f"Duplicate billing date: {raw_date}"
            )

        existing_dates[billing_date] = row_number

    all_dates = sorted(set(totals) | set(comments))

    if not all_dates:
        print("No billing records found. No changes made.")
        return

    updates = []
    next_row = len(rows) + 1

    for billing_date in all_dates:

        formatted_date = billing_date.strftime("%m/%d/%Y")
        existing_comment = ""

        if billing_date in existing_dates:
            row_number = existing_dates[billing_date]
            action = "UPDATE"

            row = rows[row_number - 1]

            if len(row) >= comment_col:
                existing_comment = row[comment_col - 1]

        else:
            row_number = next_row
            next_row += 1
            action = "INSERT"

            updates.append({
                "range": gspread.utils.rowcol_to_a1(
                    row_number, date_col
                ),
                "values": [[formatted_date]],
            })

        print(f"{action} | {formatted_date}")

        # Update the amount only when a billing amount exists.
        if billing_date in totals:
            amount = totals[billing_date]

            updates.append({
                "range": gspread.utils.rowcol_to_a1(
                    row_number, price_col
                ),
                "values": [[float(amount)]],
            })

            print(f"  Total Price: ${amount:,.2f}")

        else:
            print("  Total Price: Unchanged")

        # Preserve existing comments and append new ones.
        if billing_date in comments:

            existing_lines = {
                line.strip()
                for line in existing_comment.splitlines()
                if line.strip()
            }

            new_comments = []

            for comment in comments[billing_date]:
                if comment.strip() not in existing_lines:
                    new_comments.append(comment)
                    existing_lines.add(comment.strip())

            if new_comments:
                combined_comment = "\n".join(
                    part for part in (
                        existing_comment,
                        *new_comments,
                    )
                    if part
                )

                updates.append({
                    "range": gspread.utils.rowcol_to_a1(
                        row_number, comment_col
                    ),
                    "values": [[combined_comment]],
                })

                print(f"  unresolved: {combined_comment}")

            else:
                print("  unresolved: No new comments")

    if dry_run:
        print("\nDry run complete. No changes made.")
        return

    if updates:
        required_rows = next_row - 1

        if required_rows > worksheet.row_count:
            worksheet.add_rows(
                required_rows - worksheet.row_count
            )

        worksheet.batch_update(
            updates,
            value_input_option="RAW",
        )

        print("\nBilling spreadsheet updated successfully.")

    else:
        print("\nNo changes required.")

    """Update daily billing totals while preserving manual comments."""

    billing_id = os.environ["BILLING_GOOGLE_SHEETS_ID"]
    original_id = os.environ["GOOGLE_SHEETS_ID"]
    worksheet_name = os.environ["BILLING_WORKSHEET_NAME"]

    if not billing_id.strip() or billing_id == original_id:
        raise ValueError(
            "Billing spreadsheet must be different from "
            "the original scheduling spreadsheet."
        )

    spreadsheet = get_client(spreadsheet_id=billing_id)
    worksheet = spreadsheet.worksheet(worksheet_name)

    rows = worksheet.get_all_values()

    if not rows:
        raise ValueError("Billing worksheet has no headers.")

    headers = [header.strip() for header in rows[0]]

    for required in ("Date", "Total Price"):
        if headers.count(required) != 1:
            raise ValueError(
                f"Expected exactly one '{required}' header."
            )

    date_col = headers.index("Date") + 1
    price_col = headers.index("Total Price") + 1

    existing_dates = {}

    # Map existing dates to their actual worksheet rows.
    for row_number, row in enumerate(rows[1:], start=2):

        if len(row) < date_col:
            continue

        raw_date = row[date_col - 1].strip()

        if not raw_date:
            continue

        billing_date = None

        for date_format in (
            "%m/%d/%Y",
            "%m.%d.%Y",
            "%Y-%m-%d",
        ):
            try:
                billing_date = datetime.strptime(
                    raw_date, date_format
                ).date()
                break
            except ValueError:
                continue

        if billing_date is None:
            raise ValueError(
                f"Invalid date in billing row {row_number}: "
                f"{raw_date}"
            )

        if billing_date in existing_dates:
            raise ValueError(
                f"Duplicate billing date: {raw_date}"
            )

        existing_dates[billing_date] = row_number

    if not totals:
        print("No billing totals found. No changes made.")
        return

    updates = []
    next_row = len(rows) + 1

    for billing_date, amount in sorted(totals.items()):

        formatted_date = billing_date.strftime("%m/%d/%Y")

        if billing_date in existing_dates:
            row_number = existing_dates[billing_date]

            print(
                f"UPDATE | {formatted_date} | ${amount:,.2f}"
            )

        else:
            row_number = next_row
            next_row += 1

            print(
                f"INSERT | {formatted_date} | ${amount:,.2f}"
            )

            updates.append({
                "range": gspread.utils.rowcol_to_a1(
                    row_number, date_col
                ),
                "values": [[formatted_date]],
            })

        updates.append({
            "range": gspread.utils.rowcol_to_a1(
                row_number, price_col
            ),
            "values": [[float(amount)]],
        })

    if dry_run:
        print("\nDry run complete. No changes made.")
        return

    if updates:
        required_rows = next_row - 1

        if required_rows > worksheet.row_count:
            worksheet.add_rows(
                required_rows - worksheet.row_count
            )

        worksheet.batch_update(
            updates,
            value_input_option="USER_ENTERED",
        )

    print("\nBilling spreadsheet updated successfully.")


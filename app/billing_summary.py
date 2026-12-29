"""Calculate daily billing totals from Dropbox PDFs."""

import logging
import os
import re
import gspread

from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from dotenv import load_dotenv
from dropbox.files import FileMetadata

from apis.dropbox_api import get_dropbox_client
from app.sheet_client import get_client
from app.billing_pdf_reader import read_billing_pdf_amount

load_dotenv()

logger = logging.getLogger(__name__)

BILLING_FILENAME_PATTERN = re.compile(
    r"^(?P<date>\d{1,2}\.\d{1,2}\.\d{4})"
    r"\s+(?P<content>.+?)\.pdf$",
    re.IGNORECASE,
)

BILLING_AMOUNT_PATTERN = re.compile(
    r"^\$?(?P<amount>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)$"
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

    # Reject ambiguous filenames containing an amount
    # followed by additional text.
    if re.match(r"^[+-]?\s*\$?\s*\d", content):
        raise ValueError(
            f"Ambiguous billing amount or comment: {filename}"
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
                    yield entry.name, entry.path_lower

        if not result.has_more:
            break

        result = dbx.files_list_folder_continue(result.cursor)

def get_billing_folders():
    """Load and validate configured Dropbox billing folders."""
    raw_folders = os.getenv("DROPBOX_BILLING_FOLDERS", "")

    folders = [
        folder.strip().rstrip("/")
        for folder in raw_folders.split(",")
        if folder.strip()
    ]

    if not folders:
        raise ValueError(
            "Missing required environment variable: "
            "DROPBOX_BILLING_FOLDERS"
        )

    if any(not folder.startswith("/") for folder in folders):
        raise ValueError(
            "Billing folders must be non-root absolute Dropbox paths."
        )

    normalized_folders = [
        folder.casefold()
        for folder in folders
    ]

    if len(normalized_folders) != len(set(normalized_folders)):
        raise ValueError(
            "DROPBOX_BILLING_FOLDERS contains duplicate folders."
        )

    for index, folder in enumerate(normalized_folders):
        for other in normalized_folders[index + 1:]:
            if (
                folder.startswith(other + "/")
                or other.startswith(folder + "/")
            ):
                raise ValueError(
                    "DROPBOX_BILLING_FOLDERS contains "
                    "overlapping folders."
                )

    return folders

def calculate_billing_totals():
    """Combine billing amounts and comments from configured folders."""
    dbx = get_dropbox_client()

    folders = get_billing_folders()

    totals = defaultdict(lambda: Decimal("0.00"))
    comments = defaultdict(list)
    invalid_files = []
    incomplete_dates = set()

    for folder in folders:
        logger.info("Reading billing folder: %s", folder)

        for filename, file_path in list_billing_pdfs(dbx, folder):
            try:
                billing_date, amount, comment = (
                    parse_billing_filename(filename)
                )

            except ValueError as exc:
                invalid_files.append((file_path, str(exc)))
                logger.warning(
                    "Invalid billing filename: %s (%s)",
                    file_path,
                    exc,
                )
                continue

            # Read PDF contents when the filename has no amount
            # and contains only the generic Billing label.
            if amount is None and comment == "Billing":
                logger.info(
                    "Extracting amount from PDF: %s",
                    filename,
                )

                try:
                    amount = read_billing_pdf_amount(
                        dbx,
                        file_path,
                    )

                    comment = None

                    logger.info(
                        "Extracted billing amount: $%s",
                        amount,
                    )

                except ValueError as exc:
                    incomplete_dates.add(billing_date)

                    comment = (
                        f"PDF amount unresolved: {filename} "
                        f"({exc})"
                    )

                    logger.warning(
                        "Unable to extract billing amount: %s",
                        filename,
                    )

            if amount is not None:
                totals[billing_date] += amount

            if comment:
                if comment not in comments[billing_date]:
                    comments[billing_date].append(comment)

    if invalid_files:
        details = "\n".join(
            f"  - {file_path}: {reason}"
            for file_path, reason in invalid_files
        )

        raise ValueError(
            f"{len(invalid_files)} billing PDF(s) could not "
            "be parsed. Billing summary was not updated.\n"
            f"Invalid files:\n{details}"
        )

    # Do not publish partial amounts for dates with failed
    # PDF amount extraction.
    for billing_date in incomplete_dates:
        totals.pop(billing_date, None)

        logger.warning(
            "Preserving existing total for incomplete date: %s",
            billing_date,
        )

    return (
        dict(sorted(totals.items())),
        dict(sorted(comments.items())),
    )

def date_to_sheet_serial(billing_date):
    """Convert a date to a Google Sheets date serial."""
    return (billing_date - date(1899, 12, 30)).days

def parse_sheet_amount(raw_amount):
    """Convert an existing worksheet price to Decimal."""
    if raw_amount is None:
        return None

    cleaned = str(raw_amount).strip()

    if not cleaned:
        return None

    cleaned = cleaned.replace("$", "").replace(",", "")

    try:
        amount = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(
            f"Invalid worksheet amount: {raw_amount!r}"
        ) from exc

    if not amount.is_finite():
        raise ValueError(
            f"Invalid worksheet amount: {raw_amount!r}"
        )

    return amount

def parse_sheet_date(raw_date):
    """Normalize supported billing worksheet date formats."""
    raw_date = raw_date.strip()

    if not raw_date:
        return None

    if raw_date.casefold() in {
        "total",
        "grand total",
        "subtotal",
    }:
        return None

    date_formats = (
        "%m/%d/%Y",
        "%m/%d/%y",
        "%m.%d.%Y",
        "%Y-%m-%d",
        "%b %d, %Y",
        "%B %d, %Y",
        "%A, %B %d, %Y",
        "%a, %b %d, %Y",
    )

    for date_format in date_formats:
        try:
            return datetime.strptime(
                raw_date, date_format
            ).date()
        except ValueError:
            continue

    raise ValueError(
        f"Unsupported billing date format: {raw_date!r}"
    )

def update_billing_sheet(totals, comments, dry_run=True):
    """Update billing amounts and preserve unresolved comments."""

    billing_id = os.getenv("BILLING_GOOGLE_SHEETS_ID", "").strip()
    original_id = os.getenv("GOOGLE_SHEETS_ID", "").strip()
    worksheet_name = os.getenv("BILLING_WORKSHEET_NAME", "").strip()

    required_settings = {
        "BILLING_GOOGLE_SHEETS_ID": billing_id,
        "GOOGLE_SHEETS_ID": original_id,
        "BILLING_WORKSHEET_NAME": worksheet_name,
    }

    missing_settings = [
        name
        for name, value in required_settings.items()
        if not value
    ]

    if missing_settings:
        raise ValueError(
            "Missing required environment variables: "
            + ", ".join(missing_settings)
        )

    if billing_id == original_id:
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
    summary_rows = []

    for row_number, row in enumerate(rows[1:], start=2):

        if len(row) < date_col:
            continue

        raw_date = row[date_col - 1].strip()
        if raw_date.casefold() in {
            "total",
            "grand total",
            "subtotal",
        }:
            summary_rows.append(row_number)
            continue

        try:
            billing_date = parse_sheet_date(raw_date)
        except ValueError as exc:
            raise ValueError(
                f"Invalid date in billing row "
                f"{row_number}: {raw_date!r}. "
                "Billing summary was not updated."
            ) from exc

        if billing_date is None:
            continue

        if billing_date in existing_dates:
            previous_row = existing_dates[billing_date]

            raise ValueError(
                f"Duplicate billing date: "
                f"{billing_date.strftime('%m/%d/%Y')} "
                f"in rows {previous_row} and {row_number}. "
                "Billing summary was not updated."
            )

        existing_dates[billing_date] = row_number
    all_dates = sorted(set(totals) | set(comments))
    new_dates = set(all_dates) - set(existing_dates)

    if summary_rows and new_dates:
        raise ValueError(
            f"Summary rows found at worksheet rows "
            f"{summary_rows}. Cannot safely insert new "
            "billing dates below summary rows. "
            "Billing summary was not updated."
        )

    if not all_dates:
        print("No billing records found. No changes made.")
        return

    updates = []
    date_formats = []
    next_row = len(rows) + 1

    for billing_date in all_dates:

        updates_before = len(updates)
        formatted_date = billing_date.strftime("%m/%d/%Y")
        existing_comment = ""
        existing_amount = None

        if billing_date in existing_dates:
            row_number = existing_dates[billing_date]
            action = "UPDATE"

            row = rows[row_number - 1]

            if len(row) >= price_col:
                try:
                    existing_amount = parse_sheet_amount(
                        row[price_col - 1]
                    )
                except ValueError as exc:
                    raise ValueError(
                        f"Invalid price in billing row "
                        f"{row_number}: {row[price_col - 1]!r}"
                    ) from exc

            if len(row) >= comment_col:
                existing_comment = row[comment_col - 1]

        else:
            row_number = next_row
            next_row += 1
            action = "INSERT"

            date_cell = gspread.utils.rowcol_to_a1(
                row_number, date_col
            )

            updates.append({
                "range": date_cell,
                "values": [[date_to_sheet_serial(billing_date)]],
            })

            date_formats.append({
                "range": date_cell,
                "format": {
                    "numberFormat": {
                        "type": "DATE",
                        "pattern": "MM/dd/yyyy",
                    }
                },
            })

        # Update the amount only when it has changed.
        if billing_date in totals:
            amount = totals[billing_date]

            if existing_amount == amount:
                print(
                    f"  Total Price: Unchanged (${amount:,.2f})"
                )

            else:
                updates.append({
                    "range": gspread.utils.rowcol_to_a1(
                        row_number, price_col
                    ),
                    "values": [[float(amount)]],
                })

                if existing_amount is None:
                    print(f"  Total Price: ${amount:,.2f}")
                else:
                    logger.warning(
                        "Existing billing price differs from "
                        "Dropbox total for %s: $%s -> $%s",
                        formatted_date,
                        existing_amount,
                        amount,
                    )

                    print(
                        f"  Total Price: "
                        f"${existing_amount:,.2f} -> "
                        f"${amount:,.2f}"
                    )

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

        if len(updates) == updates_before:
            action = "UNCHANGED"

        print(f"{action} | {formatted_date}")
        print()

    if dry_run:
        print("\nDry run complete. No changes made.")
        return

    if updates:
        required_rows = next_row - 1

        if required_rows > worksheet.row_count:
            worksheet.add_rows(
                required_rows - worksheet.row_count
            )

        if date_formats:
            worksheet.batch_format(date_formats)

        worksheet.batch_update(
            updates,
            value_input_option="RAW",
        )

        print("\nBilling spreadsheet updated successfully.")

    else:
        print("\nNo changes required.")
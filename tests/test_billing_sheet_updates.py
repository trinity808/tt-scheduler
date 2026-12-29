"""Unit tests for billing worksheet updates."""

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest

from app.billing_summary import update_billing_sheet


BILLING_DATE = date(2026, 12, 14)


@pytest.fixture
def worksheet(monkeypatch):
    """Provide a mocked billing worksheet."""
    monkeypatch.setenv(
        "GOOGLE_SHEETS_ID", "scheduler-test-id"
    )
    monkeypatch.setenv(
        "BILLING_GOOGLE_SHEETS_ID", "billing-test-id"
    )
    monkeypatch.setenv(
        "BILLING_WORKSHEET_NAME", "Billing"
    )

    sheet = Mock()
    sheet.row_count = 100
    sheet.col_count = 3

    spreadsheet = Mock()
    spreadsheet.worksheet.return_value = sheet

    monkeypatch.setattr(
        "app.billing_summary.get_client",
        Mock(return_value=spreadsheet),
    )

    sheet.get_all_values.return_value = [
        ["Date ", "Total Price", "unresolved"],
        ["12/14/2026", "150", "Manual comment"],
    ]

    return sheet


def test_unchanged_price_not_rewritten(worksheet):
    """Avoid rewriting identical billing prices."""
    update_billing_sheet(
        {BILLING_DATE: Decimal("150.00")},
        {},
        dry_run=False,
    )

    worksheet.batch_update.assert_not_called()


def test_changed_price_updated(worksheet):
    """Update a price when the Dropbox total changes."""
    update_billing_sheet(
        {BILLING_DATE: Decimal("250.00")},
        {},
        dry_run=False,
    )

    worksheet.batch_update.assert_called_once()

    updates = worksheet.batch_update.call_args.args[0]

    assert {
        "range": "B2",
        "values": [[250.0]],
    } in updates


def test_existing_comment_preserved(worksheet):
    """Append new comments without losing manual comments."""
    update_billing_sheet(
        {},
        {BILLING_DATE: ["Pending approval"]},
        dry_run=False,
    )

    updates = worksheet.batch_update.call_args.args[0]

    assert {
        "range": "C2",
        "values": [["Manual comment\nPending approval"]],
    } in updates


def test_existing_comment_not_duplicated(worksheet):
    """Do not append a comment that already exists."""
    update_billing_sheet(
        {},
        {BILLING_DATE: ["Manual comment"]},
        dry_run=False,
    )

    worksheet.batch_update.assert_not_called()


def test_dry_run_does_not_write(worksheet):
    """Ensure preview mode performs no worksheet writes."""
    update_billing_sheet(
        {BILLING_DATE: Decimal("250.00")},
        {BILLING_DATE: ["Pending approval"]},
        dry_run=True,
    )

    worksheet.batch_update.assert_not_called()
    worksheet.batch_format.assert_not_called()
    worksheet.add_rows.assert_not_called()


def test_duplicate_dates_rejected(worksheet):
    """Reject duplicate dates even with different formats."""
    worksheet.get_all_values.return_value = [
        ["Date", "Total Price", "unresolved"],
        ["12/14/2026", "150", ""],
        ["Dec 14, 2026", "200", ""],
    ]

    with pytest.raises(ValueError, match="Duplicate"):
        update_billing_sheet(
            {BILLING_DATE: Decimal("350")},
            {},
            dry_run=False,
        )

    worksheet.batch_update.assert_not_called()
    worksheet.batch_format.assert_not_called()
    worksheet.add_rows.assert_not_called()


def test_invalid_date_rejected(worksheet):
    """Stop instead of silently skipping invalid dates."""
    worksheet.get_all_values.return_value = [
        ["Date", "Total Price", "unresolved"],
        ["invalid date", "150", ""],
    ]

    with pytest.raises(ValueError, match="row 2"):
        update_billing_sheet(
            {BILLING_DATE: Decimal("150")},
            {},
            dry_run=False,
        )

    worksheet.batch_update.assert_not_called()
    worksheet.batch_format.assert_not_called()
    worksheet.add_rows.assert_not_called()


def test_totals_row_blocks_new_date(worksheet):
    """Prevent inserting new dates below a totals row."""
    worksheet.get_all_values.return_value = [
        ["Date", "Total Price", "unresolved"],
        ["12/14/2026", "150", ""],
        ["Total", "150", ""],
    ]

    with pytest.raises(ValueError, match="Summary rows"):
        update_billing_sheet(
            {date(2026, 12, 15): Decimal("200")},
            {},
            dry_run=False,
        )

    worksheet.batch_update.assert_not_called()
    worksheet.batch_format.assert_not_called()
    worksheet.add_rows.assert_not_called()


def test_zero_amount_is_written(worksheet):
    """Treat zero as a valid billing amount."""
    update_billing_sheet(
        {BILLING_DATE: Decimal("0.00")},
        {},
        dry_run=False,
    )

    updates = worksheet.batch_update.call_args.args[0]

    assert {
        "range": "B2",
        "values": [[0.0]],
    } in updates


def test_new_date_stored_as_serial(worksheet):
    """Insert new dates using numeric spreadsheet dates."""
    new_date = date(2026, 12, 15)

    update_billing_sheet(
        {new_date: Decimal("200")},
        {},
        dry_run=False,
    )

    updates = worksheet.batch_update.call_args.args[0]

    expected_serial = (
        new_date - date(1899, 12, 30)
    ).days

    assert {
        "range": "A3",
        "values": [[expected_serial]],
    } in updates

    assert {
        "range": "B3",
        "values": [[200.0]],
    } in updates

    worksheet.batch_format.assert_called_once_with(
        [
            {
                "range": "A3",
                "format": {
                    "numberFormat": {
                        "type": "DATE",
                        "pattern": "MM/dd/yyyy",
                    },
                },
            },
        ]
    )

    assert (
        worksheet.batch_update.call_args.kwargs[
            "value_input_option"
        ] == "RAW"
    )


def test_repeated_run_is_idempotent(worksheet):
    """Repeated runs must not duplicate rows or comments."""
    rows = [
        ["Date", "Total Price", "unresolved"],
        ["12/14/2026", "150", "Manual comment"],
    ]

    worksheet.get_all_values.side_effect = (
        lambda: [row.copy() for row in rows]
    )

    def apply_updates(updates, **kwargs):
        """Simulate worksheet cell updates."""
        for update in updates:
            cell = update["range"]
            column = ord(cell[0]) - ord("A")
            row_index = int(cell[1:]) - 1
            value = update["values"][0][0]

            while len(rows) <= row_index:
                rows.append(["", "", ""])

            if column == 0 and isinstance(value, int):
                value = (
                    date(1899, 12, 30)
                    + timedelta(days=value)
                ).strftime("%m/%d/%Y")

            rows[row_index][column] = str(value)

    worksheet.batch_update.side_effect = apply_updates

    totals = {
        BILLING_DATE: Decimal("250"),
        date(2026, 12, 15): Decimal("200"),
    }

    comments = {
        BILLING_DATE: ["Pending approval"],
    }

    update_billing_sheet(
        totals,
        comments,
        dry_run=False,
    )

    assert len(rows) == 3
    assert rows[1][2] == (
        "Manual comment\nPending approval"
    )

    worksheet.batch_update.reset_mock()
    worksheet.batch_format.reset_mock()

    update_billing_sheet(
        totals,
        comments,
        dry_run=False,
    )

    assert len(rows) == 3
    assert rows[1][2] == (
        "Manual comment\nPending approval"
    )

    worksheet.batch_update.assert_not_called()
    worksheet.batch_format.assert_not_called()


@pytest.mark.parametrize(
    "setting",
    [
        "GOOGLE_SHEETS_ID",
        "BILLING_GOOGLE_SHEETS_ID",
        "BILLING_WORKSHEET_NAME",
    ],
)
@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_billing_configuration(
    worksheet, monkeypatch, setting, value
):
    """Reject missing or blank required configuration."""
    if value is None:
        monkeypatch.delenv(setting, raising=False)
    else:
        monkeypatch.setenv(setting, value)

    with pytest.raises(ValueError, match=setting):
        update_billing_sheet(
            {BILLING_DATE: Decimal("250")},
            {},
            dry_run=False,
        )

    worksheet.get_all_values.assert_not_called()
    worksheet.batch_update.assert_not_called()
    worksheet.batch_format.assert_not_called()
    worksheet.add_rows.assert_not_called()


def test_same_spreadsheet_rejected(
    worksheet, monkeypatch
):
    """Prevent billing writes to the scheduler spreadsheet."""
    monkeypatch.setenv(
        "BILLING_GOOGLE_SHEETS_ID",
        "scheduler-test-id",
    )

    with pytest.raises(ValueError, match="different"):
        update_billing_sheet(
            {BILLING_DATE: Decimal("250")},
            {},
            dry_run=False,
        )

    worksheet.get_all_values.assert_not_called()
    worksheet.batch_update.assert_not_called()
    worksheet.batch_format.assert_not_called()
    worksheet.add_rows.assert_not_called()


@pytest.mark.parametrize(
    "headers, expected_header",
    [
        (
            ["Total Price", "unresolved"],
            "date",
        ),
        (
            ["Date", "unresolved"],
            "total price",
        ),
        (
            ["Date", "Total Price"],
            "unresolved",
        ),
        (
            ["Date", "Date", "Total Price", "unresolved"],
            "date",
        ),
        (
            ["Date", "Total Price", "Total Price", "unresolved"],
            "total price",
        ),
        (
            ["Date", "Total Price", "unresolved", "unresolved"],
            "unresolved",
        ),
    ],
)
def test_invalid_worksheet_headers(
    worksheet, headers, expected_header
):
    """Reject missing or duplicate required headers."""
    worksheet.get_all_values.return_value = [headers]

    with pytest.raises(ValueError, match=expected_header):
        update_billing_sheet(
            {BILLING_DATE: Decimal("250")},
            {},
            dry_run=False,
        )

    worksheet.batch_update.assert_not_called()
    worksheet.batch_format.assert_not_called()
    worksheet.add_rows.assert_not_called()


def test_empty_billing_worksheet(worksheet):
    """Reject a worksheet without headers."""
    worksheet.get_all_values.return_value = []

    with pytest.raises(ValueError, match="no headers"):
        update_billing_sheet(
            {BILLING_DATE: Decimal("250")},
            {},
            dry_run=False,
        )

    worksheet.batch_update.assert_not_called()
    worksheet.batch_format.assert_not_called()
    worksheet.add_rows.assert_not_called()


@pytest.mark.parametrize(
    "price",
    [
        "invalid",
        "NaN",
        "Infinity",
    ],
)
def test_invalid_existing_price_rejected(
    worksheet, price
):
    """Reject invalid existing prices before writing."""
    worksheet.get_all_values.return_value = [
        ["Date", "Total Price", "unresolved"],
        ["12/14/2026", price, "Manual comment"],
    ]

    with pytest.raises(ValueError, match="Invalid price"):
        update_billing_sheet(
            {BILLING_DATE: Decimal("250")},
            {},
            dry_run=False,
        )

    worksheet.batch_update.assert_not_called()
    worksheet.batch_format.assert_not_called()
    worksheet.add_rows.assert_not_called()


def test_formula_like_comment_written_as_raw(worksheet):
    """Write formula-like comments as literal text."""
    worksheet.get_all_values.return_value = [
        ["Date", "Total Price", "unresolved"],
        ["12/14/2026", "150", ""],
    ]

    comment = "=SUM(1,2)"

    update_billing_sheet(
        {},
        {BILLING_DATE: [comment]},
        dry_run=False,
    )

    updates = worksheet.batch_update.call_args.args[0]

    assert {
        "range": "C2",
        "values": [[comment]],
    } in updates

    assert (
        worksheet.batch_update.call_args.kwargs[
            "value_input_option"
        ] == "RAW"
    )


def test_worksheet_expands_for_new_dates(worksheet):
    """Expand the worksheet when additional rows are required."""
    worksheet.row_count = 2

    update_billing_sheet(
        {
            date(2026, 12, 15): Decimal("200"),
            date(2026, 12, 16): Decimal("300"),
        },
        {},
        dry_run=False,
    )

    worksheet.add_rows.assert_called_once_with(2)
    worksheet.batch_format.assert_called_once()
    worksheet.batch_update.assert_called_once()


def test_unresolved_pdf_preserves_existing_price(worksheet):
    """Preserve an existing price when a PDF is unresolved."""
    update_billing_sheet(
        {},
        {
            BILLING_DATE: [
                "PDF amount unresolved: Billing.pdf"
            ],
        },
        dry_run=False,
    )

    updates = worksheet.batch_update.call_args.args[0]

    assert updates == [
        {
            "range": "C2",
            "values": [
                [
                    "Manual comment\n"
                    "PDF amount unresolved: Billing.pdf"
                ]
            ],
        },
    ]
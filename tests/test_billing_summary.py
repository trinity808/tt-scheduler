"""Unit tests for billing summary parsing and configuration."""

from datetime import date
from decimal import Decimal
from unittest.mock import Mock

import pytest

from app.billing_summary import (
    parse_billing_filename,
    parse_sheet_date,
    parse_sheet_amount,
    date_to_sheet_serial,
    get_billing_folders,
    calculate_billing_totals,
)


@pytest.mark.parametrize(
    "filename, expected_amount, expected_comment",
    [
        ("12.14.2026 Billing 150.pdf", Decimal("150"), None),
        ("12.14.2026 Billing 150.00.pdf", Decimal("150.00"), None),
        ("12.14.2026 Billing 1,250.50.pdf", Decimal("1250.50"), None),
        ("12.14.2026 Billing 0.00.pdf", Decimal("0.00"), None),
        ("12.14.2026 Billing.pdf", None, "Billing"),
        ("12.14.2026 Billing Pending approval.pdf", None, "Pending approval"),
        ("12.14.2026 Missing information.pdf", None, "Missing information"),
    ],
)
def test_parse_billing_filename(
    filename, expected_amount, expected_comment
):
    """Parse valid billing filenames."""
    assert parse_billing_filename(filename) == (
        date(2026, 12, 14),
        expected_amount,
        expected_comment,
    )


@pytest.mark.parametrize(
    "filename",
    [
        "Scan0001.pdf",
        "12.14.26 150.pdf",
        "12.14.2026 -50.pdf",
        "12.14.2026 150.555.pdf",
        "13.45.2026 150.pdf",
        "12.14.2026 150 refund.pdf",
    ],
)
def test_invalid_billing_filename(filename):
    """Reject invalid and ambiguous billing filenames."""
    with pytest.raises(ValueError):
        parse_billing_filename(filename)


@pytest.mark.parametrize(
    "value",
    [
        "12/14/2026",
        "12/14/26",
        "12.14.2026",
        "2026-12-14",
        "Dec 14, 2026",
        "December 14, 2026",
        "Monday, December 14, 2026",
    ],
)
def test_parse_sheet_date(value):
    """Normalize supported worksheet date formats."""
    assert parse_sheet_date(value) == date(2026, 12, 14)


@pytest.mark.parametrize(
    "value",
    ["", "Total", "Grand Total", "Subtotal"],
)
def test_skip_non_date_rows(value):
    """Allow blank dates and recognized summary labels."""
    assert parse_sheet_date(value) is None


@pytest.mark.parametrize(
    "value",
    ["13/45/2026", "2026-99-99", "today"],
)
def test_invalid_sheet_date(value):
    """Reject unrecognized worksheet dates."""
    with pytest.raises(ValueError):
        parse_sheet_date(value)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("950", Decimal("950")),
        ("950.00", Decimal("950.00")),
        ("$950.00", Decimal("950.00")),
        ("$1,250.50", Decimal("1250.50")),
        ("0.00", Decimal("0.00")),
        ("", None),
        (None, None),
    ],
)
def test_parse_sheet_amount(value, expected):
    """Normalize worksheet amounts for comparison."""
    assert parse_sheet_amount(value) == expected


@pytest.mark.parametrize(
    "value",
    ["invalid", "NaN", "Infinity"],
)
def test_invalid_sheet_amount(value):
    """Reject invalid or non-finite worksheet amounts."""
    with pytest.raises(ValueError):
        parse_sheet_amount(value)


def test_date_to_sheet_serial():
    """Convert dates to Google Sheets serial numbers."""
    assert date_to_sheet_serial(date(2026, 11, 20)) == 46346


def test_get_billing_folders(monkeypatch):
    """Load multiple configured billing folders."""
    monkeypatch.setenv(
        "DROPBOX_BILLING_FOLDERS",
        "/BILLING- Shelton, /BILLING- Nguyen",
    )

    assert get_billing_folders() == [
        "/BILLING- Shelton",
        "/BILLING- Nguyen",
    ]


def test_missing_billing_folders(monkeypatch):
    """Reject missing billing folder configuration."""
    monkeypatch.delenv(
        "DROPBOX_BILLING_FOLDERS",
        raising=False,
    )

    with pytest.raises(ValueError):
        get_billing_folders()


def test_duplicate_billing_folders(monkeypatch):
    """Reject duplicate billing folder configuration."""
    monkeypatch.setenv(
        "DROPBOX_BILLING_FOLDERS",
        "/Billing,/Billing",
    )

    with pytest.raises(ValueError):
        get_billing_folders()


@pytest.mark.parametrize(
    "folders",
    [
        "/Billing,/billing",
        "/Billing,/Billing/",
        "/Billing,/BILLING/",
    ],
)
def test_normalized_duplicate_billing_folders(
    monkeypatch, folders
):
    """Reject duplicate folders after normalization."""
    monkeypatch.setenv(
        "DROPBOX_BILLING_FOLDERS", folders
    )

    with pytest.raises(ValueError, match="duplicate folders"):
        get_billing_folders()


@pytest.mark.parametrize(
    "folders",
    [
        "/Billing,/Billing/November",
        "/Billing/November,/Billing",
        "/Billing,/billing/November",
    ],
)
def test_overlapping_billing_folders(monkeypatch, folders):
    """Reject overlapping recursive Dropbox folders."""
    monkeypatch.setenv(
        "DROPBOX_BILLING_FOLDERS", folders
    )

    with pytest.raises(ValueError, match="overlapping folders"):
        get_billing_folders()


@pytest.mark.parametrize(
    "folders",
    [
        "Billing",
        "/",
        "/Billing,RelativeFolder",
    ],
)
def test_invalid_billing_folder_paths(monkeypatch, folders):
    """Reject relative paths and the Dropbox root."""
    monkeypatch.setenv(
        "DROPBOX_BILLING_FOLDERS", folders
    )

    with pytest.raises(ValueError, match="absolute Dropbox paths"):
        get_billing_folders()


def test_distinct_billing_folder_prefixes(monkeypatch):
    """Allow distinct folders with similar names."""
    monkeypatch.setenv(
        "DROPBOX_BILLING_FOLDERS",
        "/Billing,/Billing Archive",
    )

    assert get_billing_folders() == [
        "/Billing",
        "/Billing Archive",
    ]


@pytest.fixture
def mock_billing_dropbox(monkeypatch):
    """Provide mocked Dropbox access for billing tests."""
    dbx = Mock()

    monkeypatch.setenv(
        "DROPBOX_BILLING_FOLDERS",
        "/Shelton,/Nguyen",
    )

    monkeypatch.setattr(
        "app.billing_summary.get_dropbox_client",
        lambda: dbx,
    )

    list_pdfs = Mock()

    monkeypatch.setattr(
        "app.billing_summary.list_billing_pdfs",
        list_pdfs,
    )

    read_pdf = Mock()

    monkeypatch.setattr(
        "app.billing_summary.read_billing_pdf_amount",
        read_pdf,
    )

    return dbx, list_pdfs, read_pdf


def test_calculate_billing_totals_across_folders(
    mock_billing_dropbox,
):
    """Combine billing amounts from all configured folders."""
    dbx, list_pdfs, read_pdf = mock_billing_dropbox

    list_pdfs.side_effect = [
        [
            (
                "12.14.2026 Billing 150.pdf",
                "/shelton/12.14.2026 billing 150.pdf",
            ),
        ],
        [
            (
                "12.14.2026 Billing 200.pdf",
                "/nguyen/12.14.2026 billing 200.pdf",
            ),
        ],
    ]

    totals, comments = calculate_billing_totals()

    assert totals == {
        date(2026, 12, 14): Decimal("350"),
    }

    assert comments == {}
    assert list_pdfs.call_count == 2
    read_pdf.assert_not_called()


def test_calculate_billing_totals_with_pdf(
    mock_billing_dropbox,
):
    """Combine filename amounts with extracted PDF amounts."""
    dbx, list_pdfs, read_pdf = mock_billing_dropbox

    list_pdfs.side_effect = [
        [
            (
                "12.14.2026 Billing.pdf",
                "/shelton/12.14.2026 billing.pdf",
            ),
        ],
        [
            (
                "12.14.2026 Billing 200.pdf",
                "/nguyen/12.14.2026 billing 200.pdf",
            ),
        ],
    ]

    read_pdf.return_value = Decimal("450.00")

    totals, comments = calculate_billing_totals()

    assert totals == {
        date(2026, 12, 14): Decimal("650.00"),
    }

    assert comments == {}

    read_pdf.assert_called_once_with(
        dbx,
        "/shelton/12.14.2026 billing.pdf",
    )


def test_invalid_billing_files_report_exact_paths(
    mock_billing_dropbox,
):
    """Report every invalid PDF using its actual Dropbox path."""
    dbx, list_pdfs, read_pdf = mock_billing_dropbox

    list_pdfs.side_effect = [
        [
            (
                "Scan0001.pdf",
                "/shelton/november/scan0001.pdf",
            ),
        ],
        [
            (
                "12.14.2026 -50.pdf",
                "/nguyen/december/12.14.2026 -50.pdf",
            ),
        ],
    ]

    with pytest.raises(ValueError) as exc_info:
        calculate_billing_totals()

    message = str(exc_info.value)

    assert "2 billing PDF(s)" in message
    assert "/shelton/november/scan0001.pdf" in message
    assert "/nguyen/december/12.14.2026 -50.pdf" in message
    assert "Billing summary was not updated" in message


def test_incomplete_pdf_preserves_daily_total(
    mock_billing_dropbox,
):
    """Do not publish partial totals when PDF extraction fails."""
    dbx, list_pdfs, read_pdf = mock_billing_dropbox

    list_pdfs.side_effect = [
        [
            (
                "12.14.2026 Billing.pdf",
                "/shelton/12.14.2026 billing.pdf",
            ),
            (
                "12.15.2026 Billing 300.pdf",
                "/shelton/12.15.2026 billing 300.pdf",
            ),
        ],
        [
            (
                "12.14.2026 Billing 200.pdf",
                "/nguyen/12.14.2026 billing 200.pdf",
            ),
        ],
    ]

    read_pdf.side_effect = ValueError(
        "PDF could not be opened or read."
    )

    totals, comments = calculate_billing_totals()

    assert date(2026, 12, 14) not in totals

    assert totals == {
        date(2026, 12, 15): Decimal("300"),
    }

    assert date(2026, 12, 14) in comments

    assert any(
        "PDF amount unresolved" in comment
        for comment in comments[date(2026, 12, 14)]
    )


def test_duplicate_billing_comments_across_folders(
    mock_billing_dropbox,
):
    """Avoid duplicate unresolved comments from multiple folders."""
    dbx, list_pdfs, read_pdf = mock_billing_dropbox

    list_pdfs.side_effect = [
        [
            (
                "12.14.2026 Billing Pending approval.pdf",
                "/shelton/pending.pdf",
            ),
        ],
        [
            (
                "12.14.2026 Billing Pending approval.pdf",
                "/nguyen/pending.pdf",
            ),
        ],
    ]

    totals, comments = calculate_billing_totals()

    assert totals == {}

    assert comments == {
        date(2026, 12, 14): ["Pending approval"],
    }

    read_pdf.assert_not_called()


def test_billing_dropbox_failure_propagates(
    mock_billing_dropbox,
):
    """Do not silently continue after a Dropbox connection failure."""
    dbx, list_pdfs, read_pdf = mock_billing_dropbox

    list_pdfs.side_effect = ConnectionError(
        "Dropbox connection failed"
    )

    with pytest.raises(
        ConnectionError,
        match="Dropbox connection failed",
    ):
        calculate_billing_totals()
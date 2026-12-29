"""Unit tests for billing PDF extraction and error handling."""

from decimal import Decimal
from unittest.mock import Mock

import pytest

from app.billing_pdf_reader import (
    extract_billing_amount,
    extract_pdf_text,
    read_billing_pdf_amount,
)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Total Amount: $450.00", Decimal("450.00")),
        ("Total 150", Decimal("150")),
        ("Grand Total: $1,250.50", Decimal("1250.50")),
        ("Total Amount: $0.00", Decimal("0.00")),
        (
            "Total Amount: $150.00\nTotal Amount: $150.00",
            Decimal("150.00"),
        ),
        ("Total Charges: $450.00", Decimal("450.00")),
        (
            "Total Charges: $450.00\nAmount Due: $0.00",
            Decimal("450.00"),
        ),
        (
            "Total Amount: $450.00\nTotal Due: $100.00",
            Decimal("450.00"),
        ),
        ("Total Charges: $0.00", Decimal("0.00")),
    ],
)
def test_extract_billing_amount(text, expected):
    """Extract valid and unambiguous billing totals."""
    assert extract_billing_amount(text) == expected


def test_conflicting_billing_amounts():
    """Reject PDFs containing conflicting totals."""
    text = (
        "Total Amount: $250.00\n"
        "Total Amount: $300.00"
    )

    with pytest.raises(ValueError, match="conflicting"):
        extract_billing_amount(text)


def test_missing_billing_amount():
    """Reject text without a recognized billing total."""
    with pytest.raises(ValueError, match="No billing total"):
        extract_billing_amount("No billing information")


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"not a valid PDF",
    ],
)
def test_invalid_pdf(content):
    """Normalize empty and corrupt PDF errors."""
    with pytest.raises(ValueError):
        extract_pdf_text(content)


def test_corrupt_downloaded_pdf():
    """Close the Dropbox response when PDF parsing fails."""
    dbx = Mock()
    response = Mock()
    response.content = b"not a valid PDF"

    dbx.files_download.return_value = (None, response)

    with pytest.raises(ValueError):
        read_billing_pdf_amount(dbx, "/Billing/test.pdf")

    response.close.assert_called_once()


def test_dropbox_download_error_propagates():
    """Do not disguise download failures as PDF parsing errors."""
    dbx = Mock()

    dbx.files_download.side_effect = ConnectionError(
        "Dropbox connection failed"
    )

    with pytest.raises(ConnectionError):
        read_billing_pdf_amount(dbx, "/Billing/test.pdf")


@pytest.mark.parametrize(
    "text",
    [
        "Amount Due: $0.00",
        "Total Due: $450.00",
        "Amount Due: $150.00\nTotal Due: $150.00",
    ],
)
def test_outstanding_balances_are_not_billing_totals(text):
    """Do not interpret outstanding balances as billing charges."""
    with pytest.raises(ValueError, match="No billing total"):
        extract_billing_amount(text)


@pytest.mark.parametrize(
    "text",
    [
        "Total Amount:\n$450.00",
        "Total Charges:\n150.00",
        "Total\n200",
    ],
)
def test_billing_amount_does_not_match_across_lines(text):
    """Reject totals that span separate lines."""
    with pytest.raises(ValueError, match="No billing total"):
        extract_billing_amount(text)


def test_conflicting_billing_labels():
    """Reject conflicting amounts under different total labels."""
    text = (
        "Total Charges: $450.00\n"
        "Grand Total: $500.00"
    )

    with pytest.raises(ValueError, match="conflicting"):
        extract_billing_amount(text)


def test_successful_downloaded_pdf(monkeypatch):
    """Extract the billing amount and close the Dropbox response."""
    dbx = Mock()
    response = Mock()
    response.content = b"mock PDF content"

    dbx.files_download.return_value = (None, response)

    extract_text = Mock(
        return_value="Total Charges: $450.00"
    )

    monkeypatch.setattr(
        "app.billing_pdf_reader.extract_pdf_text",
        extract_text,
    )

    amount = read_billing_pdf_amount(
        dbx,
        "/Billing/test.pdf",
    )

    assert amount == Decimal("450.00")

    dbx.files_download.assert_called_once_with(
        "/Billing/test.pdf"
    )

    extract_text.assert_called_once_with(
        response.content
    )

    response.close.assert_called_once()


@pytest.mark.parametrize(
    "text",
    [
        "",
        " \n\t ",
    ],
)
def test_downloaded_pdf_without_readable_text(
    monkeypatch, text
):
    """Reject PDFs without readable text and close the response."""
    dbx = Mock()
    response = Mock()
    response.content = b"mock PDF content"

    dbx.files_download.return_value = (None, response)

    monkeypatch.setattr(
        "app.billing_pdf_reader.extract_pdf_text",
        Mock(return_value=text),
    )

    with pytest.raises(
        ValueError,
        match="PDF contains no readable text",
    ):
        read_billing_pdf_amount(
            dbx,
            "/Billing/test.pdf",
        )

    response.close.assert_called_once()
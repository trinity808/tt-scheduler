
"""
Tests for app/update_service_prices.py and pricing helpers.

All tests use in-memory worksheets. No Google Sheets connection.

Run from the project root:
    python -m pytest tests/test_update_service_prices.py -v
"""

import logging
from decimal import Decimal

import pytest
from gspread.utils import a1_to_rowcol

from app.sheet_client import calculate_service_price, load_service_prices
from app.update_service_prices import (
    display_price,
    price_as_decimal,
    run_pricing,
    verify_rows,
)
from tests.fakes import FakeSpreadsheet, FakeWorksheet


PRICES = {
    "90791": Decimal("217"),
    "96101-WISC-V": Decimal("175"),
    "96101-WMS-IV": Decimal("227"),
}


class BatchWorksheet(FakeWorksheet):
    """Fake worksheet that records and applies batch writes."""

    def __init__(self, rows):
        super().__init__(rows)
        self.batch_calls = []

    def batch_update(self, data, value_input_option=None):
        self.batch_calls.append((data, value_input_option))

        for item in data:
            row, col = a1_to_rowcol(item["range"])
            self._set(row, col, item["values"][0][0])


class ReadOnlyWorksheet(FakeWorksheet):
    """Any attempted write causes the test to fail."""

    def update_cell(self, *args, **kwargs):
        raise AssertionError("Unexpected update_cell")

    def update(self, *args, **kwargs):
        raise AssertionError("Unexpected update")

    def batch_update(self, *args, **kwargs):
        raise AssertionError("Unexpected batch_update")


class MovingWorksheet(BatchWorksheet):
    """Simulates a case moving after pricing reads Ongoing."""

    def __init__(self, rows):
        super().__init__(rows)
        self.read_count = 0

    def get_all_values(self):
        self.read_count += 1

        if self.read_count == 2:
            self.delete_rows(2)

        return super().get_all_values()


def logger():
    """A logger that needs no file or Google connection."""
    result = logging.getLogger("pricing_unit_tests")
    result.addHandler(logging.NullHandler())
    return result


def services_tab(*rows, headers=None):
    if headers is None:
        headers = ["Code", "Aliases", "Name", "Price"]
    return FakeWorksheet([headers, *rows])


def sample_spreadsheet(ongoing=None, services=None):
    if ongoing is None:
        ongoing = ReadOnlyWorksheet([
            ["Case ID", "Services Requested", "Price"],
            ["100", "1. 90791 - Psychiatric Exam", "217"],
        ])

    if services is None:
        services = services_tab(
            ["90791", "", "Psychiatric Exam", "217"],
            ["96101-WISC-V", "", "WISC-V", "175"],
        )

    return FakeSpreadsheet({
        "Ongoing": ongoing,
        "Services": services,
    })


# --- Price calculation ----------------------------------------------


def test_multiple_services_and_repeated_code():
    cell = (
        "1. 90791 - Psychiatric Exam\n"
        "2. 96101-WISC-V - Wechsler\n"
        "3. 90791 - Psychiatric Exam"
    )

    assert calculate_service_price(cell, PRICES) == Decimal("609")


def test_missing_price_names_code():
    with pytest.raises(ValueError, match="96101-WJ-IV"):
        calculate_service_price(
            "1. 90791\n2. 96101-WJ-IV",
            PRICES,
        )


@pytest.mark.parametrize(
    "cell,expected",
    [
        (
            "1. 96101-WISC-V - Wechsler\n2. 90791",
            Decimal("392"),
        ),
        (
            "96101-WISC-V - Wechsler\n90791 - Psychiatric Exam",
            Decimal("392"),
        ),
        (
            "1. 96101-WISC-V\n2. 90791",
            Decimal("392"),
        ),
        (
            "1. 96101-WISC-V (added)\n2. 90791",
            Decimal("392"),
        ),
        (
            "1. 96101-WMS-IV (changed from 90791)",
            Decimal("227"),
        ),
    ],
)
def test_supported_service_cell_shapes(cell, expected):
    assert calculate_service_price(cell, PRICES) == expected


@pytest.mark.parametrize(
    "cell",
    [
        "1. 90791\nThis is a note",
        "1. 96101-WISC-V\n2. Not a service",
        "",
    ],
)
def test_unusable_service_cell_is_rejected(cell):
    with pytest.raises(ValueError):
        calculate_service_price(cell, PRICES)


def test_unreadable_line_does_not_produce_partial_total():
    cell = (
        "1. 96101-WISC-V - Wechsler\n"
        "2. INVALID CODE - Description\n"
        "3. 90791"
    )

    with pytest.raises(ValueError, match="Invalid service lines"):
        calculate_service_price(cell, PRICES)


# --- Loading the Services tab ---------------------------------------


@pytest.mark.parametrize(
    "value,expected",
    [
        ("$1,200.00", Decimal("1200.00")),
        ("1200", Decimal("1200")),
        ("1,200.5", Decimal("1200.5")),
    ],
)
def test_service_price_formats(value, expected):
    worksheet = services_tab(
        ["90791", "", "Psychiatric Exam", value]
    )

    prices, problems = load_service_prices(worksheet)

    assert prices["90791"] == expected
    assert problems == []


def test_blank_service_price_is_reported():
    worksheet = services_tab(
        ["90791", "", "Psychiatric Exam", ""]
    )

    prices, problems = load_service_prices(worksheet)

    assert "90791" not in prices
    assert any("Missing price" in p for p in problems)


def test_duplicate_service_code_is_excluded():
    worksheet = services_tab(
        ["90791", "", "First", "217"],
        ["90791", "", "Second", "300"],
    )

    prices, problems = load_service_prices(worksheet)

    assert "90791" not in prices
    assert any("Duplicate service code" in p for p in problems)


@pytest.mark.parametrize(
    "value",
    ["invalid", "NaN", "Infinity", "-10"],
)
def test_invalid_service_prices_are_rejected(value):
    worksheet = services_tab(
        ["90791", "", "Psychiatric Exam", value]
    )

    prices, problems = load_service_prices(worksheet)

    assert "90791" not in prices
    assert problems


def test_duplicate_headers_are_reported():
    worksheet = services_tab(
        ["90791", "", "Psychiatric Exam", "217", "300"],
        headers=["Code", "Aliases", "Name", "Price", "Price"],
    )

    prices, problems = load_service_prices(worksheet)

    assert prices == {}
    assert any("Price" in p for p in problems)


def test_blank_duplicate_headers_do_not_crash():
    worksheet = services_tab(
        ["90791", "", "", "217", ""],
        headers=["Code", "", "", "Price", ""],
    )

    prices, problems = load_service_prices(worksheet)

    assert prices["90791"] == Decimal("217")
    assert problems == []


# --- Existing Price formatting --------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("$1,200.00", Decimal("1200.00")),
        ("1200", Decimal("1200")),
        ("1,200.5", Decimal("1200.5")),
        ("", None),
        ("abc", None),
        ("NaN", None),
    ],
)
def test_existing_price_formats(text, expected):
    assert price_as_decimal(text) == expected


def test_old_price_display():
    assert display_price("") == "(blank)"
    assert display_price("abc") == "abc"
    assert display_price("1200") == "$1200.00"


# --- Preview and live updates ---------------------------------------


def test_preview_never_writes():
    ongoing = ReadOnlyWorksheet([
        ["Case ID", "Services Requested", "Price"],
        ["100", "1. 90791", ""],
    ])

    result = run_pricing(
        sample_spreadsheet(ongoing=ongoing),
        live=False,
        logger=logger(),
    )

    assert result == 0
    assert ongoing.writes == []


def test_unchanged_price_is_not_written():
    ongoing = ReadOnlyWorksheet([
        ["Case ID", "Services Requested", "Price"],
        ["100", "1. 90791", "$217.00"],
    ])

    result = run_pricing(
        sample_spreadsheet(ongoing=ongoing),
        live=True,
        logger=logger(),
    )

    assert result == 0
    assert ongoing.writes == []


def test_live_uses_one_batch_for_multiple_cases():
    ongoing = BatchWorksheet([
        ["Case ID", "Services Requested", "Price"],
        ["100", "1. 90791", ""],
        ["101", "1. 96101-WISC-V", ""],
    ])

    result = run_pricing(
        sample_spreadsheet(ongoing=ongoing),
        live=True,
        logger=logger(),
    )

    assert result == 0
    assert len(ongoing.batch_calls) == 1
    assert ongoing.batch_calls[0][1] == "RAW"
    assert ongoing.value(2, "Price") == 217.0
    assert ongoing.value(3, "Price") == 175.0


def test_skipped_case_returns_nonzero_without_writing():
    ongoing = ReadOnlyWorksheet([
        ["Case ID", "Services Requested", "Price"],
        ["100", "1. 96101-WJ-IV", ""],
    ])

    result = run_pricing(
        sample_spreadsheet(ongoing=ongoing),
        live=False,
        logger=logger(),
    )

    assert result == 1
    assert ongoing.writes == []


def test_row_movement_aborts_before_batch_write():
    ongoing = MovingWorksheet([
        ["Case ID", "Services Requested", "Price"],
        ["100", "1. 90791", ""],
        ["101", "1. 96101-WISC-V", ""],
    ])

    with pytest.raises(RuntimeError, match="rows changed"):
        run_pricing(
            sample_spreadsheet(ongoing=ongoing),
            live=True,
            logger=logger(),
        )

    assert ongoing.batch_calls == []
    assert ongoing.writes == []

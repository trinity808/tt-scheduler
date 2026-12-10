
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

@pytest.mark.parametrize("live", [False, True])
def test_duplicate_case_ids_fail_before_calculation(monkeypatch, live):
    """Duplicate Case IDs must fail before calculating or writing."""
    from app import update_service_prices as pricing

    ongoing = ReadOnlyWorksheet([
        ["Case ID", "Services Requested", "Price"],
        ["100", "1. 90791", ""],
        [" 100 ", "1. 96101-WISC-V", ""],
    ])

    def must_not_calculate(*args, **kwargs):
        raise AssertionError("Pricing started before duplicate validation")

    monkeypatch.setattr(
        pricing, "calculate_service_price", must_not_calculate
    )

    with pytest.raises(ValueError, match="Duplicate Case IDs"):
        run_pricing(
            sample_spreadsheet(ongoing=ongoing),
            live=live,
            logger=logger(),
        )

    assert ongoing.writes == []


def test_main_failure_prints_error_and_logs_traceback(
    monkeypatch, tmp_path, capsys
):
    """Fatal errors must reach stderr and the configured error log."""
    from app import update_service_prices as pricing

    monkeypatch.setattr(
        pricing,
        "load_config",
        lambda: {
            "health_check": {"log_folder": str(tmp_path)}
        },
    )

    def fail_pricing(*args, **kwargs):
        raise ValueError("Missing column: Price")

    monkeypatch.setattr(pricing, "run_pricing", fail_pricing)

    result = pricing.main(
        argv=[],
        spreadsheet=object(),
        pause=False,
    )

    assert result == 2

    error_output = capsys.readouterr().err
    assert "Pricing failed: Missing column: Price" in error_output
    assert str(tmp_path / "pricing_error.log") in error_output

    error_log = (tmp_path / "pricing_error.log").read_text()
    assert "Traceback" in error_log
    assert "Missing column: Price" in error_log


def test_pricing_logger_uses_configured_folder(tmp_path):
    """Both pricing logs must use health_check.log_folder."""
    from app.update_service_prices import setup_pricing_logger

    settings = {
        "health_check": {
            "log_folder": str(tmp_path),
        }
    }

    pricing_logger = setup_pricing_logger(settings)
    pricing_logger.info("Custom pricing log folder test")
    pricing_logger.error("Custom pricing error log test")

    normal_log = tmp_path / "pricing.log"
    error_log = tmp_path / "pricing_error.log"

    assert normal_log.exists()
    assert error_log.exists()

    assert "Custom pricing log folder test" in normal_log.read_text()
    assert "Custom pricing error log test" in error_log.read_text()


@pytest.mark.parametrize(
    "configured_value,expected_seconds",
    [
        (30, 1800),
        (0, 900),
        (-5, 900),
        (0.5, 900),
        (None, 900),
        (True, 900),
        ("invalid", 900),
    ],
)
def test_main_uses_validated_lock_timeout(
    monkeypatch, tmp_path, configured_value, expected_seconds
):
    """Live pricing must use the validated settings-based timeout."""
    from app import update_service_prices as pricing

    settings = {
        "health_check": {"log_folder": str(tmp_path)},
        "sweep_lock_stale_minutes": configured_value,
    }

    monkeypatch.setattr(pricing, "load_config", lambda: settings)
    monkeypatch.setattr(pricing, "run_pricing", lambda *args: 0)

    received = []
    fake_lock = object()

    def fake_acquire(filename, mode, stale_seconds):
        received.append((filename, mode, stale_seconds))
        return fake_lock

    monkeypatch.setattr(pricing, "acquire", fake_acquire)
    monkeypatch.setattr(pricing, "release", lambda lock: True)

    result = pricing.main(
        argv=["--live"],
        spreadsheet=object(),
        pause=False,
    )

    assert result == 0
    assert received == [
        ("pricing.lock", "live", expected_seconds)
    ]


def test_missing_config_uses_defaults_and_logs_warning(
    monkeypatch, tmp_path
):
    """Unreadable settings must not crash the pricing command."""
    from app import update_service_prices as pricing

    monkeypatch.chdir(tmp_path)

    def missing_config():
        raise FileNotFoundError("settings.json not found")

    monkeypatch.setattr(pricing, "load_config", missing_config)
    monkeypatch.setattr(pricing, "run_pricing", lambda *args: 0)

    result = pricing.main(
        argv=[],
        spreadsheet=object(),
        pause=False,
    )

    assert result == 0

    log_file = tmp_path / "logs" / "pricing.log"
    assert log_file.exists()

    log_text = log_file.read_text()
    assert "Could not read config/settings.json" in log_text
    assert "default log folder" in log_text

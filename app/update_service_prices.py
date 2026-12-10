
"""
Recalculate prices for cases in the Ongoing tab.

Prices come from the Services tab. Each occurrence of a service
code is counted, including repeated codes.

Only Ongoing cases are repriced; Finished cases are not changed.
The Comments sweep is independent of this command.

Preview by default. Use --live to write prices.
A live run uses pricing.lock and verifies row identities before
batch-writing the Price column.

The pricing lock prevents overlapping pricing runs and coordinates
with screenshot matching and manual case movement.
"""

import argparse
import logging
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

from gspread.utils import rowcol_to_a1

from app.run_lock import (
    LockHeld,
    acquire,
    release,
    minutes_from_config,
)
from app.config_loader import load_config
from app.sheet_client import (
    calculate_service_price,
    get_client,
    get_header_map,
    load_service_prices,
)


PRICE_LOCK = "pricing.lock"


def setup_pricing_logger(settings):
    """Create a dedicated logger for pricing runs."""
    log_dir = Path(
        settings.get("health_check", {}).get("log_folder", "logs")
    )
    log_dir.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("trinity_pricing")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(message)s"
    )

    for filename, level in (
        ("pricing.log", logging.INFO),
        ("pricing_error.log", logging.ERROR),
    ):
        handler = logging.FileHandler(
            log_dir / filename,
            encoding="utf-8",
        )
        handler.setLevel(level)
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    return logger


def emit(logger, message, level=logging.INFO):
    """Print a message and save it in the pricing log."""
    print(message)
    logger.log(level, message)


def display_price(value):
    """Format the original cell value without adding an invalid $."""
    text = str(value).strip()

    if not text:
        return "(blank)"

    try:
        number = Decimal(
            text.replace("$", "").replace(",", "")
        )
        if number.is_finite():
            return f"${number:.2f}"
    except InvalidOperation:
        pass

    return text


def price_as_decimal(value):
    """Return a valid existing price, or None."""
    try:
        number = Decimal(
            str(value).replace("$", "").replace(",", "").strip()
        )
    except InvalidOperation:
        return None

    return number if number.is_finite() else None


def calculate_updates(ongoing, prices, headers, logger):
    """Build proposed updates without writing to Google Sheets."""
    rows = ongoing.get_all_values()

    case_id_index = headers["Case ID"] - 1
    case_ids = [
        row[case_id_index].strip()
        for row in rows[1:]
        if case_id_index < len(row)
        and row[case_id_index].strip()
    ]

    if len(case_ids) != len(set(case_ids)):
        raise ValueError(
            "Duplicate Case IDs found in Ongoing. "
            "Correct them before running pricing."
        )

    updates = []
    unchanged = 0
    skipped = 0

    def get_value(row, column):
        index = headers[column] - 1
        return row[index] if index < len(row) else ""

    for row_number, row in enumerate(rows[1:], start=2):
        case_id = get_value(row, "Case ID").strip()

        if not case_id:
            continue

        services = get_value(row, "Services Requested")
        old_price = get_value(row, "Price")

        try:
            total = calculate_service_price(services, prices)
        except ValueError as error:
            skipped += 1
            emit(
                logger,
                f"Case {case_id}: SKIPPED - {error}",
                logging.WARNING,
            )
            continue

        existing = price_as_decimal(old_price)

        if existing == total:
            unchanged += 1
            emit(
                logger,
                f"Case {case_id}: UNCHANGED - ${total:.2f}",
            )
            continue

        updates.append({
            "row_number": row_number,
            "case_id": case_id,
            "old_price": old_price,
            "total": total,
        })

    return rows, updates, unchanged, skipped


def verify_rows(ongoing, original_rows, headers, updates):
    """
    Check that case identities have not shifted before writing.

    This detects row changes before verification but does not
    make the subsequent batch write atomic with the check.
    """
    latest_rows = ongoing.get_all_values()
    case_index = headers["Case ID"] - 1

    def case_ids(rows):
        return [
            row[case_index].strip()
            if case_index < len(row) else ""
            for row in rows[1:]
        ]

    if case_ids(latest_rows) != case_ids(original_rows):
        raise RuntimeError(
            "Ongoing case rows changed during pricing. "
            "No prices were written. Run the command again."
        )

    for update in updates:
        row_number = update["row_number"]
        row = latest_rows[row_number - 1]
        actual_id = (
            row[case_index].strip()
            if case_index < len(row) else ""
        )

        if actual_id != update["case_id"]:
            raise RuntimeError(
                f"Case ID mismatch at row {row_number}: "
                f"expected {update['case_id']}, got {actual_id}. "
                "No prices were written."
            )


def run_pricing(spreadsheet, live, logger):
    """Calculate prices and optionally batch-write eligible changes."""
    ongoing = spreadsheet.worksheet("Ongoing")
    services_tab = spreadsheet.worksheet("Services")

    prices, price_problems = load_service_prices(services_tab)

    if price_problems:
        emit(
            logger,
            "\nServices tab needs attention:",
            logging.WARNING,
        )
        for problem in price_problems:
            emit(logger, f"  - {problem}", logging.WARNING)

    headers = get_header_map(ongoing)

    for required in ("Case ID", "Services Requested", "Price"):
        if required not in headers:
            raise ValueError(f"Missing column: {required}")

    original_rows, updates, unchanged, skipped = (
        calculate_updates(ongoing, prices, headers, logger)
    )

    changed = 0

    if live and updates:
        verify_rows(ongoing, original_rows, headers, updates)

        price_column = headers["Price"]

        batch = [
            {
                "range": rowcol_to_a1(
                    update["row_number"], price_column
                ),
                "values": [[float(update["total"])]],
            }
            for update in updates
        ]

        ongoing.batch_update(
            batch,
            value_input_option="RAW",
        )

        changed = len(updates)

        for update in updates:
            emit(
                logger,
                f"Case {update['case_id']}: UPDATED "
                f"{display_price(update['old_price'])} "
                f"-> ${update['total']:.2f}",
            )

    elif not live:
        for update in updates:
            emit(
                logger,
                f"Case {update['case_id']}: WOULD UPDATE "
                f"{display_price(update['old_price'])} "
                f"-> ${update['total']:.2f}",
            )

        changed = len(updates)

    action = "updated" if live else "would update"

    emit(
        logger,
        f"\nSummary: {changed} {action}, "
        f"{unchanged} unchanged, {skipped} skipped.",
    )

    # A skipped case requires attention, even when other rows succeed.
    return 1 if skipped else 0


def main(argv=None, spreadsheet=None, pause=None):
    """Run the pricing command and return its exit code."""
    parser = argparse.ArgumentParser(
        description="Recalculate prices for Ongoing cases."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Write updated prices to Google Sheets.",
    )
    parser.add_argument(
        "--pause",
        action="store_true",
        help="Wait for Enter before closing.",
    )

    args = parser.parse_args(argv)

    config_problem = None
    try:
        settings = load_config()
    except Exception as error:
        settings = {}
        config_problem = error

    logger = setup_pricing_logger(settings)

    if config_problem is not None:
        logger.warning(
            "Could not read config/settings.json (%s), so the default log "
            "folder is used.",
            config_problem,
        )

    minutes, problem = minutes_from_config(settings)

    if problem:
        logger.warning(problem)

    lock_stale_seconds = minutes * 60

    lock = None
    exit_code = 0

    try:
        if args.live:
            try:
                lock = acquire(
                    PRICE_LOCK,
                    "live",
                    lock_stale_seconds,
                )
            except LockHeld as error:
                emit(
                    logger,
                    f"Pricing skipped: {error}",
                    logging.ERROR,
                )
                return 2

        mode = "live" if args.live else "preview"
        emit(logger, f"Pricing started ({mode})")

        if spreadsheet is None:
            spreadsheet = get_client()

        exit_code = run_pricing(
            spreadsheet,
            args.live,
            logger,
        )

        emit(logger, f"Pricing finished ({mode})")
        return exit_code

    except Exception as error:
        logger.exception("Pricing failed")

        log_dir = Path(
            settings.get("health_check", {}).get("log_folder", "logs")
        )
        error_log = log_dir / "pricing_error.log"

        print(
            f"Pricing failed: {error} (details in {error_log})",
            file=sys.stderr,
        )
        return 2

    finally:
        # Release the lock only after pricing has finished or failed.
        if lock is not None:
            if not release(lock):
                logger.warning(
                    "Pricing lock was no longer owned by this run."
                )

        if pause if pause is not None else args.pause:
            try:
                input("\nPress Enter to close...")
            except EOFError:
                pass


if __name__ == "__main__":
    sys.exit(main())

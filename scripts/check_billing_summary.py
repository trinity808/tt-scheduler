
"""Run the billing summary manually.

Dry run:
    python -m scripts.check_billing_summary

Live run:
    python -m scripts.check_billing_summary --live
"""

import argparse
import logging

from app.billing_summary import (
    calculate_billing_totals,
    update_billing_sheet,
)


def main():
    """Calculate and update the daily billing summary."""

    parser = argparse.ArgumentParser(
        description="Calculate daily billing totals."
    )

    parser.add_argument(
        "--live",
        action="store_true",
        help=(
            "Write billing totals to Google Sheets. "
            "Without this flag, no worksheet changes are made."
        ),
    )

    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    totals, comments = calculate_billing_totals()

    update_billing_sheet(
        totals,
        comments,
        dry_run=not args.live,
    )


if __name__ == "__main__":
    main()

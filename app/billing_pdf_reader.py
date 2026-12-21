"""Extract billing totals from PDF documents stored in Dropbox."""

import re
from decimal import Decimal

import pymupdf

TOTAL_AMOUNT_PATTERN = re.compile(
    r"^[ \t]*(?:Grand Total|Total Amount|Total Due|Amount Due|Total)"
    r"[ \t]*:?\s*\$?[ \t]*"
    r"(?P<amount>(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2})[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)


def extract_pdf_text(pdf_bytes):
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as document:
        return "\n".join(page.get_text() for page in document)


def extract_billing_amount(text):
    amounts = {
        Decimal(match.group("amount").replace(",", ""))
        for match in TOTAL_AMOUNT_PATTERN.finditer(text)
    }
    if not amounts:
        raise ValueError("No billing total found in PDF.")
    if len(amounts) > 1:
        raise ValueError("Multiple conflicting billing totals found in PDF.")
    return amounts.pop()


def read_billing_pdf_amount(dbx, file_path):
    _, response = dbx.files_download(file_path)
    try:
        text = extract_pdf_text(response.content)
    finally:
        response.close()
    if not text.strip():
        raise ValueError("PDF contains no readable text.")
    return extract_billing_amount(text)

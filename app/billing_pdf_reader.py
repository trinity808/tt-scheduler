"""Extract billing totals from PDF documents stored in Dropbox."""

import io
import re
from decimal import Decimal

import pdfplumber
from pdfminer.pdfexceptions import PDFException


TOTAL_AMOUNT_PATTERN = re.compile(
    r"^[ \t]*(?:Grand Total|Total Amount|Total Charges|Total)"
    r"[ \t]*:?[ \t]*\$?[ \t]*"
    r"(?P<amount>(?:\d{1,3}(?:,\d{3})+|\d+)"
    r"(?:\.\d{1,2})?)[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)


def extract_pdf_text(pdf_bytes):
    """Extract text from a PDF without saving it locally."""
    if not pdf_bytes:
        raise ValueError("PDF file is empty.")

    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as document:
            return "\n".join(
                page.extract_text() or ""
                for page in document.pages
            )

    except (PDFException, pdfplumber.utils.exceptions.PdfminerException) as exc:
        raise ValueError("PDF could not be opened or read.") from exc


def extract_billing_amount(text):
    """Extract one unambiguous billing total."""
    amounts = {
        Decimal(match.group("amount").replace(",", ""))
        for match in TOTAL_AMOUNT_PATTERN.finditer(text)
    }

    if not amounts:
        raise ValueError("No billing total found in PDF.")

    if len(amounts) > 1:
        raise ValueError(
            "Multiple conflicting billing totals found in PDF."
        )

    return amounts.pop()


def read_billing_pdf_amount(dbx, file_path):
    """Download a billing PDF and extract its total amount."""
    _, response = dbx.files_download(file_path)

    try:
        text = extract_pdf_text(response.content)
    finally:
        response.close()

    if not text.strip():
        raise ValueError("PDF contains no readable text.")

    return extract_billing_amount(text)
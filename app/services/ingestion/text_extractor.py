"""
Per-page text extraction using pdfplumber.

pdfplumber is used (not PyMuPDF) for text because it reliably handles:
  - text layers in tagged PDFs
  - tables (extract_tables)
  - positioned text with layout awareness

Returns one dict per page with raw_text and a flag if extraction failed.
"""

from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber


@dataclass
class PageText:
    page_number: int          # 1-indexed
    raw_text: str             # extracted text, may be empty string
    extraction_failed: bool   # True if pdfplumber returned None or raised
    char_count: int           # number of characters (0 on failure)


def extract_text_from_pdf(pdf_path: Path) -> list[PageText]:
    """
    Extract raw text from every page of a PDF.

    - Pages with no extractable text (e.g. scanned / image-only pages)
      return an empty string with extraction_failed=True.
    - Never raises — failures are captured per-page.

    Returns a list of PageText, one per page, sorted by page number.
    """
    results: list[PageText] = []

    with pdfplumber.open(str(pdf_path)) as pdf:
        for i, page in enumerate(pdf.pages, start=1):
            try:
                text = page.extract_text(x_tolerance=2, y_tolerance=2)
                if text is None:
                    text = ""
                    failed = True
                else:
                    text = text.strip()
                    failed = len(text) == 0
                results.append(
                    PageText(
                        page_number=i,
                        raw_text=text,
                        extraction_failed=failed,
                        char_count=len(text),
                    )
                )
            except Exception as exc:
                results.append(
                    PageText(
                        page_number=i,
                        raw_text="",
                        extraction_failed=True,
                        char_count=0,
                    )
                )

    return results


def get_page_count(pdf_path: Path) -> int:
    """Return the total number of pages in a PDF."""
    with pdfplumber.open(str(pdf_path)) as pdf:
        return len(pdf.pages)

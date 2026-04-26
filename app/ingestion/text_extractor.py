"""
Per-page text extraction using pdfplumber.

pdfplumber is used (not PyMuPDF) for text because it reliably handles:
  - text layers in tagged PDFs
  - tables (extract_tables)
  - positioned text with layout awareness

Returns one dict per page with raw_text and a flag if extraction failed.

Post-extraction filtering (Phase E.1):
The Vulcan OmniPro manual has a repeating page footer ("Item 57812
For technical questions...Page N") and a vertical sidebar breadcrumb
that pdfplumber reads with glyphs reversed ("yteFaS" = "Safety").
``_scrub_boilerplate()`` strips both before the text lands in the
chunk table.  Pattern set is small, specific, and grep-friendly; safe
for documents that don't contain these patterns.
"""

import re
from dataclasses import dataclass
from pathlib import Path

import pdfplumber


# Page-footer pattern: every Vulcan manual page starts with this line.
# Broad enough to catch variants across documents with similar footers.
_FOOTER_RE = re.compile(
    r"""^\s*Item\s+\d+\s+For\s+technical\s+questions.*?Page\s+\d+\s*$""",
    re.IGNORECASE | re.VERBOSE,
)

# Reversed sidebar labels.  The manual's vertical nav bar contains
# {Safety, cOntROlS, WiRe, Stick, tig, tipS, Welding, Maintenance} but
# pdfplumber emits each word reversed letter-by-letter.  Matching the
# exact orphaned forms keeps false-positive risk near zero — these
# strings are highly unlikely to appear in real prose.
_REVERSED_SIDEBAR_TOKENS = frozenset({
    "ytefas",       # Safety
    "slortnoc",     # cOntROlS
    "eriw",         # WiRe
    "kcits",        # Stick
    "git",          # tig
    "spit",         # tipS
    "gnidlew",      # Welding
    "ecnanetniam",  # Maintenance
})


def _is_reversed_sidebar_line(line: str) -> bool:
    """True when a line is an orphan reversed sidebar label.  Checks
    the whole line (trimmed) against the known reversed-token set —
    partial matches inside paragraphs don't count."""
    token = line.strip().lower()
    if not token:
        return False
    # Bare "/" separator line that appears between reversed labels.
    if token == "/":
        return True
    return token in _REVERSED_SIDEBAR_TOKENS


def _scrub_boilerplate(raw: str) -> str:
    """Strip the page footer + reversed sidebar from a page's raw text.
    Preserves blank-line structure only where it separates real content."""
    if not raw:
        return raw
    kept: list[str] = []
    for line in raw.splitlines():
        if _FOOTER_RE.match(line):
            continue
        if _is_reversed_sidebar_line(line):
            continue
        kept.append(line)
    # Collapse 2+ consecutive blank lines to a single blank (common
    # after stripping consecutive sidebar tokens).
    out: list[str] = []
    blank_run = 0
    for line in kept:
        if line.strip() == "":
            blank_run += 1
            if blank_run <= 1:
                out.append(line)
        else:
            blank_run = 0
            out.append(line)
    return "\n".join(out).strip()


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
                    text = _scrub_boilerplate(text.strip())
                    failed = len(text) == 0
                results.append(
                    PageText(
                        page_number=i,
                        raw_text=text,
                        extraction_failed=failed,
                        char_count=len(text),
                    )
                )
            except Exception:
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

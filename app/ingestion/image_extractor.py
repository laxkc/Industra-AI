"""
Per-page image extraction using PyMuPDF (fitz).

Strategy per page:
  1. Always render a full-page screenshot at 72 DPI.
     - Saved as page_{N:03d}_screenshot.png
     - Gives Claude spatial context: heading positions, text flow,
       where diagrams sit relative to steps and captions.
     - 72 DPI is enough for layout recognition; prose is read from the
       PyMuPDF text extraction, not OCR'd off the screenshot.

  2. Also extract large embedded images as individual crops.
     - Saved as page_{N:03d}_img_{M:03d}.png
     - "Large" means width >= 100px AND height >= 100px.
     - Tiny junk objects (bullets, border rules, logos) are discarded.
     - Gives Claude high-res detail: pin labels, wire gauges, part numbers,
       dimension tolerances, and small text inside diagrams.

  Pages with no large embedded images get the screenshot only.
  Pages with large embedded images get screenshot + crops.

Returns a list of PageImages, one per page.
"""

import logging
import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import fitz  # PyMuPDF

logger = logging.getLogger(__name__)

# Minimum pixel dimension to treat an embedded image as a real diagram.
# Images smaller than this in either dimension are discarded as junk
# (bullets, border rules, repeated header logos, etc.).
_MIN_IMAGE_DIM = 100


@contextmanager
def _suppress_c_stderr():
    """
    Suppress C-library writes to stderr (fd 2) for the duration of the block.

    Python's contextlib.redirect_stderr only redirects sys.stderr (the Python
    stream object). Native libraries like MuPDF write directly to file
    descriptor 2, bypassing sys.stderr entirely — so redirect_stderr has no
    effect on them. This context manager uses os.dup2 to redirect the actual
    OS-level fd 2 to /dev/null, then restores it on exit.

    Thread-safety: redirecting fd 2 affects the whole process for the duration.
    Safe here because image extraction runs once per document on a single
    thread, before the parallel structuring workers start.
    """
    devnull_fd = os.open(os.devnull, os.O_WRONLY)
    saved_fd = os.dup(2)
    try:
        os.dup2(devnull_fd, 2)
        yield
    finally:
        os.dup2(saved_fd, 2)
        os.close(saved_fd)
        os.close(devnull_fd)


def _is_large_image(width: int, height: int) -> bool:
    """
    Return True if both dimensions meet the minimum threshold.

    doc.extract_image() returns 'width' and 'height' directly in the dict,
    so no Pixmap creation is needed just for the size check.

    Threshold: _MIN_IMAGE_DIM (100px) in both axes.
    Filters out bullets (8×8), border rules (600×3), small logos (120×40).
    """
    return width >= _MIN_IMAGE_DIM and height >= _MIN_IMAGE_DIM


@dataclass
class PageImages:
    page_number: int             # 1-indexed
    image_paths: list[Path]      # paths of large embedded image crops
    screenshot_path: Path | None # always populated unless extraction_failed
    extraction_failed: bool      # True if an unexpected exception occurred


def extract_images_from_pdf(pdf_path: Path, images_dir: Path) -> list[PageImages]:
    """
    Extract images from every page of a PDF.

    Per page:
      - A full-page screenshot is ALWAYS taken (96 DPI).
      - Large embedded images (>= 100×100 px) are ALSO saved as crops.
      - Small/junk images (bullets, rules, logos) are silently discarded.

    Never raises — failures are captured per-page in extraction_failed.
    MuPDF structural warnings are suppressed from stderr via os.dup2.

    Returns a list of PageImages, one per page, sorted by page number.
    """
    results: list[PageImages] = []

    # Suppress benign MuPDF stderr warnings (e.g. "No common ancestor in
    # structure tree"). MuPDF writes to fd 2 directly from C code — Python's
    # redirect_stderr has no effect on it. _suppress_c_stderr() redirects the
    # raw OS file descriptor so nothing reaches the server log.
    with _suppress_c_stderr():
        doc = fitz.open(str(pdf_path))
    logger.debug("Opened PDF %s (%d pages)", pdf_path.name, len(doc))

    for page_index in range(len(doc)):
        page_number = page_index + 1
        page = doc[page_index]

        try:
            image_paths: list[Path] = []

            # ── Step 1: extract large embedded images as crops ────────────────
            # doc.extract_image() returns a dict with 'image' bytes, 'width',
            # 'height', and 'ext'. We use width/height to filter junk before
            # writing any bytes to disk.
            image_list = page.get_images(full=True)

            for img_index, img_info in enumerate(image_list, start=1):
                xref = img_info[0]
                try:
                    base_image = doc.extract_image(xref)
                    w = base_image.get("width", 0)
                    h = base_image.get("height", 0)

                    # Discard junk: bullets, rules, logos, tiny icons
                    if not _is_large_image(w, h):
                        logger.debug(
                            "Page %d: discarding junk image xref=%d (%dx%d px)",
                            page_number, xref, w, h,
                        )
                        continue

                    image_bytes = base_image["image"]
                    ext = base_image.get("ext", "png")

                    # Always save as PNG for consistency downstream
                    dest_path = images_dir / f"page_{page_number:03d}_img_{img_index:03d}.png"

                    if ext.lower() != "png":
                        # Convert to PNG via a fitz Pixmap
                        pix = fitz.Pixmap(fitz.csRGB, fitz.Pixmap(image_bytes))
                        dest_path.write_bytes(pix.tobytes("png"))
                    else:
                        dest_path.write_bytes(image_bytes)

                    image_paths.append(dest_path)
                    logger.debug(
                        "Page %d: saved large crop %s (%dx%d px)",
                        page_number, dest_path.name, w, h,
                    )

                except Exception:
                    # Single image failure should not abort the page
                    continue

            # ── Step 2: always take a full-page screenshot ────────────────────
            # Screenshot runs unconditionally — even when large crops were found.
            # It gives Claude the complete visual layout (heading positions, text
            # flow, where each diagram sits relative to surrounding steps).
            # 72 DPI (PyMuPDF native) → ~612×792 px for US Letter, ~650 image
            # tokens per page. Anything higher wastes ITPM budget since prose
            # comes from text extraction, not OCR.
            pix = page.get_pixmap(alpha=False)
            screenshot_path = images_dir / f"page_{page_number:03d}_screenshot.png"
            pix.save(str(screenshot_path))
            logger.debug("Page %d: screenshot saved (%dx%d px)", page_number, pix.width, pix.height)

            results.append(
                PageImages(
                    page_number=page_number,
                    image_paths=image_paths,
                    screenshot_path=screenshot_path,
                    extraction_failed=False,
                )
            )

        except Exception:
            logger.exception("Page %d: extraction failed", page_number)
            results.append(
                PageImages(
                    page_number=page_number,
                    image_paths=[],
                    screenshot_path=None,
                    extraction_failed=True,
                )
            )

    doc.close()
    return results

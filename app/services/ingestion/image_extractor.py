"""
Per-page image extraction using PyMuPDF (fitz).

Strategy per page:
  1. Extract all embedded images (get_images).
     - Saves each as page_{N:03d}_img_{M:03d}.png
  2. Fallback: if a page has zero embedded images, render the full page
     as a PNG screenshot at 150 DPI.
     - Saves as page_{N:03d}_screenshot.png
     - Captures diagram-only pages that have no extractable image objects.

Returns a list of PageImages, one per page.
"""

from dataclasses import dataclass, field
from pathlib import Path

import fitz  # PyMuPDF


@dataclass
class PageImages:
    page_number: int             # 1-indexed
    image_paths: list[Path]      # paths of extracted embedded images
    screenshot_path: Path | None # populated only when fallback triggered
    extraction_failed: bool      # True if an unexpected exception occurred


def extract_images_from_pdf(pdf_path: Path, images_dir: Path) -> list[PageImages]:
    """
    Extract images from every page of a PDF.

    - Embedded images are extracted and saved individually.
    - Pages with no embedded images get a full-page screenshot as fallback.
    - Never raises — failures are captured per-page.

    Returns a list of PageImages, one per page, sorted by page number.
    """
    results: list[PageImages] = []

    doc = fitz.open(str(pdf_path))

    for page_index in range(len(doc)):
        page_number = page_index + 1
        page = doc[page_index]

        try:
            image_paths: list[Path] = []
            screenshot: Path | None = None

            # ── Step 1: extract embedded images ──────────────────────────────
            image_list = page.get_images(full=True)

            for img_index, img_info in enumerate(image_list, start=1):
                xref = img_info[0]
                try:
                    base_image = doc.extract_image(xref)
                    image_bytes = base_image["image"]
                    ext = base_image.get("ext", "png")

                    # Always save as PNG for consistency
                    dest_path = images_dir / f"page_{page_number:03d}_img_{img_index:03d}.png"

                    if ext.lower() != "png":
                        # Convert to PNG via a fitz Pixmap
                        pix = fitz.Pixmap(fitz.csRGB, fitz.Pixmap(image_bytes))
                        dest_path.write_bytes(pix.tobytes("png"))
                    else:
                        dest_path.write_bytes(image_bytes)

                    image_paths.append(dest_path)

                except Exception:
                    # Single image failure should not abort the page
                    continue

            # ── Step 2: fallback screenshot if no embedded images ─────────────
            if not image_paths:
                # 150 DPI = matrix scale of 150/72 ≈ 2.0833
                mat = fitz.Matrix(150 / 72, 150 / 72)
                pix = page.get_pixmap(matrix=mat, alpha=False)
                dest_path = images_dir / f"page_{page_number:03d}_screenshot.png"
                dest_path.write_bytes(pix.tobytes("png"))
                screenshot = dest_path

            results.append(
                PageImages(
                    page_number=page_number,
                    image_paths=image_paths,
                    screenshot_path=screenshot,
                    extraction_failed=False,
                )
            )

        except Exception as exc:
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

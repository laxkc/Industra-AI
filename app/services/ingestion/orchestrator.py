"""
Ingestion orchestrator — coordinates text and image extraction per page,
assembles the per-page JSON, and writes it to disk.

Output per page (written to storage/documents/{doc_id}/pages/page_NNN.json):
{
    "page_number": 1,
    "raw_text": "...",
    "text_extraction_failed": false,
    "char_count": 1234,
    "image_paths": [
        "/assets/documents/{doc_id}/images/page_001_img_001.png"
    ],
    "screenshot_path": "/assets/documents/{doc_id}/images/page_001_screenshot.png"
}

screenshot_path is ALWAYS populated (never null) — a full-page screenshot is
taken for every page regardless of whether embedded images were found.
image_paths contains only large embedded image crops (>= 100×100 px).
Junk objects (bullets, rules, logos) are filtered out in image_extractor.

image_paths and screenshot_path are stored as API-relative URLs so the
frontend can render them directly.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app.services.ingestion.image_extractor import extract_images_from_pdf
from app.services.ingestion.text_extractor import extract_text_from_pdf, get_page_count
from app.services.storage import (
    images_dir,
    save_page_json,
    asset_url_path,
)


@dataclass
class IngestionResult:
    document_id: str
    total_pages: int
    pages_with_text: int
    pages_without_text: int   # text extraction failed or empty
    total_images: int          # large embedded image crops saved
    total_screenshots: int     # full-page screenshots taken (should equal total_pages)
    page_data: list[dict]      # one dict per page, matches JSON on disk


def run_ingestion(
    document_id: str,
    pdf_path: Path,
    progress_callback: Callable[[int, str], None] | None = None,
) -> IngestionResult:
    """
    Full Phase 1 ingestion for one PDF.

    progress_callback(percent: int, message: str) is called at key stages
    so the job runner can update the DB without this module knowing about it.
    """

    def _progress(pct: int, msg: str) -> None:
        if progress_callback:
            progress_callback(pct, msg)

    _progress(5, "Opening PDF…")
    total_pages = get_page_count(pdf_path)
    _progress(10, f"PDF opened — {total_pages} pages found")

    # ── Phase A: text extraction (10% → 45%) ─────────────────────────────────
    _progress(10, "Extracting text…")
    text_results = extract_text_from_pdf(pdf_path)
    _progress(45, f"Text extracted from {total_pages} pages")

    # ── Phase B: image extraction (45% → 80%) ────────────────────────────────
    _progress(45, "Extracting images…")
    img_dir = images_dir(document_id)
    image_results = extract_images_from_pdf(pdf_path, img_dir)
    _progress(80, "Images extracted")

    # ── Phase C: assemble and write per-page JSON (80% → 95%) ─────────────────
    _progress(80, "Assembling page data…")

    # Build lookup maps keyed by page_number
    text_by_page = {t.page_number: t for t in text_results}
    images_by_page = {i.page_number: i for i in image_results}

    page_data: list[dict] = []
    total_images = 0
    total_screenshots = 0
    pages_with_text = 0
    pages_without_text = 0

    for page_num in range(1, total_pages + 1):
        text_info = text_by_page.get(page_num)
        img_info = images_by_page.get(page_num)

        # Text fields
        raw_text = text_info.raw_text if text_info else ""
        text_failed = text_info.extraction_failed if text_info else True
        char_count = text_info.char_count if text_info else 0

        if text_failed or char_count == 0:
            pages_without_text += 1
        else:
            pages_with_text += 1

        # Image fields — store as API URL paths
        image_url_paths: list[str] = []
        screenshot_url: str | None = None

        if img_info and not img_info.extraction_failed:
            for p in img_info.image_paths:
                image_url_paths.append(asset_url_path(p))
                total_images += 1
            # screenshot_path is always populated — no null guard needed
            screenshot_url = asset_url_path(img_info.screenshot_path)
            total_screenshots += 1

        page_record = {
            "page_number": page_num,
            "raw_text": raw_text,
            "text_extraction_failed": text_failed,
            "char_count": char_count,
            "image_paths": image_url_paths,
            "screenshot_path": screenshot_url,
        }

        save_page_json(document_id, page_num, page_record)
        page_data.append(page_record)

        # Incremental progress within this phase
        pct = 80 + int((page_num / total_pages) * 15)
        _progress(pct, f"Assembled page {page_num}/{total_pages}")

    _progress(95, "Page data written to disk")

    return IngestionResult(
        document_id=document_id,
        total_pages=total_pages,
        pages_with_text=pages_with_text,
        pages_without_text=pages_without_text,
        total_images=total_images,
        total_screenshots=total_screenshots,
        page_data=page_data,
    )

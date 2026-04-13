"""
Local filesystem operations for document storage.

Layout:
    app/storage/
    └── documents/
        └── {document_id}/
            ├── original.pdf
            ├── pages/
            │   ├── page_001.json
            │   └── ...
            └── images/
                ├── page_001_img_001.png
                └── ...
"""

import json
import shutil
from pathlib import Path

from app.config import DOCUMENTS_DIR


# ── Directory helpers ─────────────────────────────────────────────────────────

def document_dir(document_id: str) -> Path:
    return DOCUMENTS_DIR / document_id


def pages_dir(document_id: str) -> Path:
    return document_dir(document_id) / "pages"


def images_dir(document_id: str) -> Path:
    return document_dir(document_id) / "images"


def original_pdf_path(document_id: str) -> Path:
    return document_dir(document_id) / "original.pdf"


def page_json_path(document_id: str, page_number: int) -> Path:
    return pages_dir(document_id) / f"page_{page_number:03d}.json"


def image_path(document_id: str, page_number: int, image_index: int) -> Path:
    return images_dir(document_id) / f"page_{page_number:03d}_img_{image_index:03d}.png"


def screenshot_path(document_id: str, page_number: int) -> Path:
    return images_dir(document_id) / f"page_{page_number:03d}_screenshot.png"


# ── Lifecycle ─────────────────────────────────────────────────────────────────

def create_document_dirs(document_id: str) -> None:
    """Create all subdirectories for a document on upload."""
    pages_dir(document_id).mkdir(parents=True, exist_ok=True)
    images_dir(document_id).mkdir(parents=True, exist_ok=True)


def delete_document_dirs(document_id: str) -> None:
    """Remove all stored files for a document."""
    target = document_dir(document_id)
    if target.exists():
        shutil.rmtree(target)


# ── File operations ───────────────────────────────────────────────────────────

def save_uploaded_pdf(document_id: str, file_bytes: bytes) -> Path:
    """Write the raw uploaded PDF bytes to disk and return the path."""
    dest = original_pdf_path(document_id)
    dest.write_bytes(file_bytes)
    return dest


def save_image_bytes(path: Path, data: bytes) -> None:
    """Write raw image bytes to a given path."""
    path.write_bytes(data)


def save_page_json(document_id: str, page_number: int, data: dict) -> Path:
    """Serialise per-page extraction result to JSON on disk."""
    dest = page_json_path(document_id, page_number)
    dest.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    return dest


def load_page_json(document_id: str, page_number: int) -> dict | None:
    """Read a page JSON file and return its contents, or None if missing."""
    path = page_json_path(document_id, page_number)
    if not path.exists():
        return None
    return json.loads(path.read_text())


def list_page_jsons(document_id: str) -> list[dict]:
    """Return all page JSON objects for a document, sorted by page number."""
    dir_path = pages_dir(document_id)
    if not dir_path.exists():
        return []
    results = []
    for p in sorted(dir_path.glob("page_*.json")):
        results.append(json.loads(p.read_text()))
    return results


def asset_url_path(absolute_path: Path) -> str:
    """
    Convert an absolute storage path to an API-relative URL path.
    e.g. /app/storage/documents/{id}/images/page_001_img_001.png
         → /assets/documents/{id}/images/page_001_img_001.png
    """
    try:
        rel = absolute_path.relative_to(DOCUMENTS_DIR.parent)
        return f"/assets/{rel}"
    except ValueError:
        return str(absolute_path)

"""
Phase 6 — Storage Layer.

Closes the relationship gaps between PostgreSQL tables:

  documents
    └─ document_versions
         ├─ sections  (Phase 3)
         │    ├─ chunks  (section_id FK — Phase 6)
         │    └─ assets  (section_id FK — Phase 6)
         └─ pages    (Phase 2)

Public API
----------
  link_chunks_to_sections(document_id, version_id)  → int  (rows updated)
  link_assets_to_sections(document_id, version_id)  → int  (rows updated)
  get_section_for_chunk(chunk_id)                   → dict | None
  get_chunks_for_section(section_id)                → list[dict]
  get_assets_for_section(section_id)                → list[dict]
  get_document_hierarchy(document_id)               → nested dict
  check_integrity(document_id, version_id)          → IntegrityReport
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, asdict
from pathlib import Path

from app.config import STORAGE_ROOT
from app.database import get_db


def _url_to_fs_path(url_path: str) -> str:
    """
    Convert a stored URL path back to an absolute filesystem path.
    /assets/documents/{id}/images/foo.png
      → {STORAGE_ROOT}/documents/{id}/images/foo.png
    """
    # Strip the leading /assets prefix — STORAGE_ROOT IS the /assets mount root
    if url_path.startswith("/assets/"):
        relative = url_path[len("/assets/"):]
        return str(STORAGE_ROOT / relative)
    return url_path


# ── Backfill helpers ──────────────────────────────────────────────────────────

def _get_version_id(document_id: str) -> str | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM document_versions WHERE document_id = %s ORDER BY version_number DESC LIMIT 1",
            (document_id,),
        ).fetchone()
    return str(row["id"]) if row else None


def link_chunks_to_sections(document_id: str, version_id: str) -> int:
    """
    Resolve section_id for every chunk in this document version using
    page-range containment:

      chunk.section_id = the section with the largest page_number
                         that is <= chunk.page_number
                         within the same document_version_id

    Returns the number of chunk rows updated.
    """
    with get_db() as conn:
        result = conn.execute(
            """
            UPDATE chunks c
            SET    section_id = (
                       SELECT s.id
                       FROM   sections s
                       WHERE  s.document_version_id = c.document_version_id
                         AND  s.page_number <= c.page_number
                       ORDER  BY s.page_number DESC
                       LIMIT  1
                   )
            WHERE  c.document_version_id = %s
              AND  c.section_id IS NULL
            """,
            (version_id,),
        )
        updated = result.rowcount
    return updated


def link_assets_to_sections(document_id: str, version_id: str) -> int:
    """
    Same containment rule for assets (figure images).
    Returns the number of asset rows updated.
    """
    with get_db() as conn:
        result = conn.execute(
            """
            UPDATE assets a
            SET    section_id = (
                       SELECT s.id
                       FROM   sections s
                       WHERE  s.document_version_id = a.document_version_id
                         AND  s.page_number <= a.page_number
                       ORDER  BY s.page_number DESC
                       LIMIT  1
                   )
            WHERE  a.document_version_id = %s
              AND  a.section_id IS NULL
            """,
            (version_id,),
        )
        updated = result.rowcount
    return updated


# ── Relationship traversal ────────────────────────────────────────────────────

def get_section_for_chunk(chunk_id: str) -> dict | None:
    """Return the section row that owns this chunk (via section_id FK)."""
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT s.id, s.heading, s.page_number, s.order_index
            FROM   chunks c
            JOIN   sections s ON s.id = c.section_id
            WHERE  c.id = %s
            """,
            (chunk_id,),
        ).fetchone()
    return dict(row) if row else None


def get_chunks_for_section(section_id: str) -> list[dict]:
    """Return all chunks belonging to a section, ordered by chunk_index."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, chunk_index, chunk_type, page_number,
                   section_heading, text, image_path
            FROM   chunks
            WHERE  section_id = %s
            ORDER  BY chunk_index
            """,
            (section_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_assets_for_section(section_id: str) -> list[dict]:
    """Return all figure assets belonging to a section."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, page_number, asset_type, label, image_path
            FROM   assets
            WHERE  section_id = %s
            ORDER  BY page_number, label
            """,
            (section_id,),
        ).fetchall()
    return [dict(r) for r in rows]


# ── Document hierarchy ────────────────────────────────────────────────────────

def get_document_hierarchy(document_id: str) -> dict:
    """
    Return the full nested document tree:

      document
        └─ sections[]
             ├─ chunks[]   (chunk_index, chunk_type, text_preview)
             └─ assets[]   (label, asset_type, image_path)
    """
    with get_db() as conn:
        doc = conn.execute(
            "SELECT id, original_filename, status, latest_version_id FROM documents WHERE id = %s",
            (document_id,),
        ).fetchone()
        if not doc:
            return {}

        version_id = str(doc["latest_version_id"]) if doc["latest_version_id"] else None
        if not version_id:
            return {
                "document_id": str(doc["id"]),
                "filename": doc["original_filename"],
                "status": doc["status"],
                "sections": [],
            }

        sections = conn.execute(
            """
            SELECT id, heading, page_number, order_index
            FROM   sections
            WHERE  document_version_id = %s
            ORDER  BY order_index
            """,
            (version_id,),
        ).fetchall()

        result_sections = []
        for sec in sections:
            sec_id = str(sec["id"])

            chunks = conn.execute(
                """
                SELECT chunk_index, chunk_type, page_number, text, image_path
                FROM   chunks
                WHERE  section_id = %s
                ORDER  BY chunk_index
                """,
                (sec_id,),
            ).fetchall()

            assets = conn.execute(
                """
                SELECT label, asset_type, image_path, page_number
                FROM   assets
                WHERE  section_id = %s
                ORDER  BY page_number, label
                """,
                (sec_id,),
            ).fetchall()

            result_sections.append({
                "section_id": sec_id,
                "heading": sec["heading"],
                "start_page": sec["page_number"],
                "order_index": sec["order_index"],
                "chunk_count": len(chunks),
                "asset_count": len(assets),
                "chunks": [
                    {
                        "chunk_index": c["chunk_index"],
                        "chunk_type": c["chunk_type"],
                        "page_number": c["page_number"],
                        "text_preview": c["text"][:120] + "…" if len(c["text"]) > 120 else c["text"],
                        "has_image": c["image_path"] is not None,
                    }
                    for c in chunks
                ],
                "assets": [
                    {
                        "label": a["label"],
                        "asset_type": a["asset_type"],
                        "image_path": a["image_path"],
                        "page_number": a["page_number"],
                    }
                    for a in assets
                ],
            })

    return {
        "document_id": str(doc["id"]),
        "filename": doc["original_filename"],
        "status": doc["status"],
        "total_sections": len(result_sections),
        "sections": result_sections,
    }


# ── Integrity check ───────────────────────────────────────────────────────────

@dataclass
class IntegrityReport:
    document_id: str
    total_sections: int = 0
    total_chunks: int = 0
    total_assets: int = 0
    orphan_chunks: int = 0      # chunks with section_id IS NULL
    orphan_assets: int = 0      # assets with section_id IS NULL
    missing_images: int = 0     # assets where image_path file is absent on disk
    ok: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


def check_integrity(document_id: str, version_id: str) -> IntegrityReport:
    """
    Verify relational integrity for a document version.

    Checks:
      1. No orphan chunks  (section_id IS NULL)
      2. No orphan assets  (section_id IS NULL)
      3. No missing image files on disk
    """
    report = IntegrityReport(document_id=document_id)

    with get_db() as conn:
        # Section count
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM sections WHERE document_version_id = %s",
            (version_id,),
        ).fetchone()
        report.total_sections = row["n"]

        # Chunk counts
        row = conn.execute(
            "SELECT COUNT(*) AS total, COUNT(section_id) AS linked FROM chunks WHERE document_version_id = %s",
            (version_id,),
        ).fetchone()
        report.total_chunks = row["total"]
        report.orphan_chunks = row["total"] - row["linked"]

        # Asset counts
        row = conn.execute(
            "SELECT COUNT(*) AS total, COUNT(section_id) AS linked FROM assets WHERE document_version_id = %s",
            (version_id,),
        ).fetchone()
        report.total_assets = row["total"]
        report.orphan_assets = row["total"] - row["linked"]

        # Missing image files
        asset_paths = conn.execute(
            "SELECT image_path FROM assets WHERE document_version_id = %s",
            (version_id,),
        ).fetchall()

    missing = sum(
        1 for r in asset_paths
        if r["image_path"] and not os.path.exists(_url_to_fs_path(r["image_path"]))
    )
    report.missing_images = missing

    report.ok = (
        report.orphan_chunks == 0
        and report.orphan_assets == 0
        and report.missing_images == 0
    )

    return report

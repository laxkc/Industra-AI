"""Structure phase — call Claude vision on every parsed page in parallel.

Reads the per-page JSONs from disk, enriches each with a ``structured``
block from Claude (section title, steps, figures, tables, page type),
and persists the result to Postgres.

Parallelism: a ThreadPoolExecutor with MAX_WORKERS=5 runs Claude calls
concurrently (~5× speedup vs sequential for large PDFs).

Thread safety:
- ``structure_page()`` never raises (returns a safe default on failure).
- Progress callbacks open their own DB connection per call.
- DB writes happen after all futures complete, in page order, on the
  main thread — no locking required.
"""

import json
import uuid
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Callable

from app.config import DOCUMENTS_DIR, INGEST_MAX_WORKERS
from app.database import get_db
from app.ingestion.page_structurer import structure_page
from app.storage import list_page_jsons, page_json_path

# Concurrent Claude calls during the structure phase.  Sourced from
# config so deploys can tune it without patching source.  Default 2 is
# safe for Haiku Tier 1 (50K ITPM) on 48-page vision ingests.
MAX_WORKERS = INGEST_MAX_WORKERS


# Phase 3A — values that the chunker would render as the literal
# "Untitled" section heading.  ``None`` and empty / whitespace-only
# strings are obvious; the literal "Untitled" string is included so
# a re-run on already-degraded data also gets the carry-forward.
_BLANK_SECTION_VALUES = frozenset({None, "", "Untitled"})


def _section_title_is_blank(title: str | None) -> bool:
    """True when the structured page's ``section_title`` would render
    as ``"Untitled"`` downstream.  See ``_BLANK_SECTION_VALUES``."""
    if title is None:
        return True
    stripped = title.strip()
    if not stripped:
        return True
    return stripped == "Untitled"


def create_document_version(document_id: str, storage_root: str) -> str:
    """
    Insert a document_version row and return its id.
    Also updates documents.latest_version_id.
    """
    version_id = str(uuid.uuid4())

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO document_versions
                (id, document_id, version_number, parser_name, parser_version, artifact_path)
            VALUES (%s, %s, 1, 'claude-page-parser', '2', %s)
            """,
            (version_id, document_id, storage_root),
        )
        conn.execute(
            "UPDATE documents SET latest_version_id = %s, updated_at = NOW() WHERE id = %s",
            (version_id, document_id),
        )

    return version_id


def get_existing_version(document_id: str) -> str | None:
    """Return the existing version_id for this document, or None."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM document_versions WHERE document_id = %s ORDER BY version_number DESC LIMIT 1",
            (document_id,),
        ).fetchone()
    return str(row["id"]) if row else None


def _structured_to_markdown(structured: dict, page_data: dict) -> str:
    """
    Convert a structured page dict to a readable markdown string for DB storage.
    The pages.markdown column is used for display and downstream processing.
    """
    lines = []

    section = structured.get("section_title")
    if section:
        lines.append(f"## {section}\n")

    lines.append(f"**Page {structured['page_number']}**  ")
    lines.append(f"Type: `{structured.get('page_type', 'other')}`\n")

    raw = page_data.get("raw_text", "").strip()
    if raw:
        lines.append(raw)
        lines.append("")

    steps = structured.get("steps") or []
    if steps:
        lines.append("\n### Steps\n")
        for s in steps:
            lines.append(f"- {s}")
        lines.append("")

    figures = structured.get("figures") or []
    for fig in figures:
        lines.append(f"\n**Figure:** {fig.get('description', '')}")
        labels = fig.get("labels") or []
        if labels:
            lines.append(f"Labels: {', '.join(labels)}")
        lines.append("")

    # v2 structured tables — render before the legacy one-liner.
    tables = structured.get("tables") or []
    for tbl in tables:
        caption = tbl.get("caption") or ""
        lines.append("\n**Table" + (f": {caption}" if caption else "") + "**")
        headers = tbl.get("headers") or []
        if headers:
            lines.append("| " + " | ".join(headers) + " |")
            lines.append("|" + "|".join(["---"] * len(headers)) + "|")
            for row in tbl.get("rows") or []:
                cells = [str(row.get(h, "")) for h in headers]
                lines.append("| " + " | ".join(cells) + " |")
        if tbl.get("notes"):
            lines.append(f"\n*Notes:* {tbl['notes']}")
        lines.append("")

    # v2 troubleshooting rows.
    table_rows = structured.get("table_rows") or []
    if table_rows:
        lines.append("\n### Troubleshooting\n")
        for row in table_rows:
            problem = row.get("problem") or ""
            causes = row.get("causes") or []
            solutions = row.get("solutions") or []
            lines.append(f"- **{problem}**")
            if causes:
                lines.append(f"  - Causes: {'; '.join(causes)}")
            if solutions:
                lines.append(f"  - Solutions: {'; '.join(solutions)}")
        lines.append("")

    # v2 warnings (verbatim).
    warnings = structured.get("warnings") or []
    for w in warnings:
        if isinstance(w, dict):
            text = w.get("text") or ""
            sev = (w.get("severity") or "warning").upper()
        else:
            text = str(w)
            sev = "WARNING"
        lines.append(f"\n> **{sev}:** {text}")

    # Legacy one-liner — kept for back-compat when tables[] is empty.
    if not tables and structured.get("has_table") and structured.get("table_description"):
        lines.append(f"\n**Table:** {structured['table_description']}\n")

    return "\n".join(lines)


def _upsert_page_row(version_id: str, structured: dict, page_data: dict) -> None:
    """Insert or replace a row in the pages table for this page."""
    page_number = structured["page_number"]
    markdown = _structured_to_markdown(structured, page_data)

    # Best image: screenshot takes priority (full layout context)
    image_path = page_data.get("screenshot_path") or (
        page_data["image_paths"][0] if page_data.get("image_paths") else None
    )

    row_id = str(uuid.uuid4())

    with get_db() as conn:
        # Delete existing row for this version+page (idempotent re-runs)
        conn.execute(
            "DELETE FROM pages WHERE document_version_id = %s AND page_number = %s",
            (version_id, page_number),
        )
        conn.execute(
            """
            INSERT INTO pages (id, document_version_id, page_number, markdown, image_path)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (row_id, version_id, page_number, markdown, image_path),
        )


@dataclass
class StructuringResult:
    document_id: str
    version_id: str
    total_pages: int
    structured_ok: int
    parse_failed: int
    new_sections_found: int


def run_structure(
    document_id: str,
    progress_callback: Callable[[int, str], None] | None = None,
) -> StructuringResult:
    """Structure every parsed page in parallel, persist to DB in page order."""

    def _progress(pct: int, msg: str) -> None:
        if progress_callback:
            progress_callback(pct, msg)

    _progress(5, "Creating document version…")

    # Create or reuse document version
    version_id = get_existing_version(document_id)
    if not version_id:
        storage_root = str(DOCUMENTS_DIR / document_id)
        version_id = create_document_version(document_id, storage_root)

    _progress(8, "Loading parsed pages…")

    # Load parsed page JSONs
    pages = list_page_jsons(document_id)
    if not pages:
        raise RuntimeError(f"No page JSONs found for document {document_id}. Document must be parsed first.")

    total = len(pages)
    structured_ok = 0
    parse_failed = 0
    new_sections = 0

    _progress(10, f"Starting structuring — {total} pages")

    # Step 3a: fan-out — submit all pages to the thread pool
    # futures_by_index[i] maps original page index → Future[StructuredPage]
    # so we can collect results in page order after all calls complete.
    futures_by_index: dict[int, Future] = {}

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        for i, page_data in enumerate(pages):
            futures_by_index[i] = executor.submit(structure_page, page_data)

        # Step 3b: report progress as futures complete (main thread only)
        # as_completed yields each future the moment it finishes — this drives
        # the progress bar without waiting for the slowest page to block others.
        completed_count = 0
        for _ in as_completed(futures_by_index.values()):
            completed_count += 1
            pct = 10 + int((completed_count / total) * 80)  # 10% → 90%
            _progress(pct, f"Structuring pages… {completed_count}/{total}")

    # executor.__exit__ above blocks until every future is done before we proceed.

    # Step 3c: collect results in original page order, then write.
    # All futures are already resolved — .result() returns immediately.
    # Writing in original order ensures page_number sequence is preserved
    # in DB AND lets Phase 3A's carry-forward fix-up see the previous
    # page's title before processing the current one.
    last_known_section: str | None = None
    carried_forward_count = 0
    for i, page_data in enumerate(pages):
        structured = futures_by_index[i].result()
        page_number = page_data["page_number"]

        # Phase 3A — carry-forward fallback.  Claude vision occasionally
        # returns ``section_title=null`` (or "" or "Untitled") on a
        # continuation page, which lands as ``section_heading="Untitled"``
        # on every chunk emitted from that page.  Bug-trace evidence:
        # page 23's chunks rendered as ``Page 23 · Untitled`` in the
        # template-fallback bullets.  This step inherits the most-recent
        # known title from a previous page in the same run, matching
        # how human readers parse continuation pages.
        #
        # Skip the fix-up on parse_failed pages — overriding a failed
        # page's null with a real title would mask the failure in the
        # DB and confuse downstream debugging.
        if (
            not structured.parse_failed
            and last_known_section
            and _section_title_is_blank(structured.section_title)
        ):
            structured.section_title = last_known_section
            carried_forward_count += 1
        elif (
            not structured.parse_failed
            and not _section_title_is_blank(structured.section_title)
        ):
            last_known_section = structured.section_title

        structured_dict = structured.to_dict()

        if structured.parse_failed:
            parse_failed += 1
        else:
            structured_ok += 1
            if structured.is_new_section:
                new_sections += 1

        # Enrich on-disk page JSON (additive — parse fields preserved)
        page_data["structured"] = structured_dict
        dest = page_json_path(document_id, page_number)
        dest.write_text(json.dumps(page_data, ensure_ascii=False, indent=2))

        # Persist to DB pages table
        _upsert_page_row(version_id, structured_dict, page_data)
    if carried_forward_count:
        # Surface the count in the operator log so re-ingestion runs
        # can be compared (a falling carried-forward count means the
        # vision model is returning section titles more reliably).
        import logging
        logging.getLogger(__name__).info(
            "structure_phase: carried section_title forward to %d page(s) "
            "out of %d for document %s",
            carried_forward_count, total, document_id,
        )

    _progress(92, "Finalising…")

    # Step 4: update document status to structured
    with get_db() as conn:
        conn.execute(
            "UPDATE documents SET status = 'structured', updated_at = NOW() WHERE id = %s",
            (document_id,),
        )

    _progress(95, "Done — saving summary")

    return StructuringResult(
        document_id=document_id,
        version_id=version_id,
        total_pages=total,
        structured_ok=structured_ok,
        parse_failed=parse_failed,
        new_sections_found=new_sections,
    )

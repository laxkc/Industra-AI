"""
Phase 3 — Section Reconstruction.

Merges Phase 2 structured pages into logical sections using three signals:

  1. is_new_section = True  → always start a new section
  2. continues_previous = True → always merge into the current section
  3. section_title changes AND continues_previous = False → start new section

Output: one row per section in the PostgreSQL sections table:
  id                  UUID
  document_version_id UUID
  page_number         INTEGER   (first page of this section)
  heading             TEXT      (section title; "Untitled" for cover/titleless pages)
  order_index         INTEGER   (0-based insertion order)
  content             TEXT      (merged markdown: raw_text + steps + figure descriptions)
"""

import uuid
from dataclasses import dataclass, field
from typing import Callable

from app.database import get_db


# ── Data class ────────────────────────────────────────────────────────────────

@dataclass
class Section:
    heading: str
    start_page: int
    end_page: int
    page_numbers: list[int] = field(default_factory=list)
    content_parts: list[str] = field(default_factory=list)  # one entry per page

    def merged_content(self) -> str:
        return "\n\n".join(p for p in self.content_parts if p.strip())


# ── Content builder (one page → text block) ──────────────────────────────────

def _page_content(page_data: dict) -> str:
    """
    Build a rich text block for one page to include in the merged section content.

    Includes:
      - Raw extracted text
      - Procedural steps (prefixed with "Steps:")
      - Figure descriptions (prefixed with "Figure:")
      - Table description if present
    """
    structured = page_data.get("structured", {})
    raw_text = page_data.get("raw_text", "").strip()

    parts: list[str] = []

    if raw_text:
        parts.append(raw_text)

    steps = structured.get("steps") or []
    if steps:
        parts.append("Steps:\n" + "\n".join(f"  {s}" for s in steps))

    figures = structured.get("figures") or []
    for fig in figures:
        desc = fig.get("description", "").strip()
        labels = fig.get("labels") or []
        fig_text = f"Figure: {desc}"
        if labels:
            fig_text += f"\nLabels: {', '.join(labels)}"
        if fig_text.strip():
            parts.append(fig_text)

    if structured.get("has_table") and structured.get("table_description"):
        parts.append(f"Table: {structured['table_description']}")

    return "\n\n".join(parts)


# ── Merge algorithm ───────────────────────────────────────────────────────────

def _should_start_new_section(
    page_structured: dict,
    current_heading: str | None,
) -> bool:
    """
    Decide whether this page opens a new section.

    Rules (evaluated in priority order):
      1. continues_previous = True  → definitely NOT a new section
      2. is_new_section = True       → definitely IS a new section
      3. section_title differs from current heading (and not None) → new section
      4. Otherwise → continue current section
    """
    if page_structured.get("continues_previous", False):
        return False

    if page_structured.get("is_new_section", False):
        return True

    page_title = page_structured.get("section_title")
    if page_title and page_title != current_heading:
        return True

    return False


def reconstruct_sections(pages: list[dict]) -> list[Section]:
    """
    Given a list of page dicts (sorted by page_number, each containing a 'structured' key),
    return a list of Section objects in page order.
    """
    sections: list[Section] = []
    current: Section | None = None

    for page_data in pages:
        structured = page_data.get("structured", {})
        page_number = page_data["page_number"]
        page_title = structured.get("section_title") or "Untitled"
        content = _page_content(page_data)

        current_heading = current.heading if current else None

        if current is None or _should_start_new_section(structured, current_heading):
            # Close previous section (already appended to list)
            current = Section(
                heading=page_title,
                start_page=page_number,
                end_page=page_number,
                page_numbers=[page_number],
                content_parts=[content],
            )
            sections.append(current)
        else:
            # Merge into current section
            current.end_page = page_number
            current.page_numbers.append(page_number)
            current.content_parts.append(content)
            # Update heading if this page has a non-null section_title
            if structured.get("section_title"):
                current.heading = structured["section_title"]

    return sections


# ── DB persistence ────────────────────────────────────────────────────────────

def upsert_sections(version_id: str, sections: list[Section]) -> None:
    """
    Delete all existing sections for this version and insert fresh ones.
    Idempotent — safe to re-run.
    """
    with get_db() as conn:
        # Wipe old rows for this version
        conn.execute(
            "DELETE FROM sections WHERE document_version_id = %s",
            (version_id,),
        )

        for order_index, section in enumerate(sections):
            conn.execute(
                """
                INSERT INTO sections
                    (id, document_version_id, page_number, heading, order_index, content)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    str(uuid.uuid4()),
                    version_id,
                    section.start_page,
                    section.heading,
                    order_index,
                    section.merged_content(),
                ),
            )


# ── Result dataclass ──────────────────────────────────────────────────────────

@dataclass
class ReconstructionResult:
    document_id: str
    version_id: str
    total_pages: int
    total_sections: int
    avg_pages_per_section: float

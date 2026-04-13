"""
Phase 4 — Chunking.

Converts Phase 2 structured page data into retrieval-ready chunks.

Chunk types:
  "text"   — narrative / descriptive raw text (split if > MAX_CHARS)
  "steps"  — all procedural steps on a page (kept atomic, never split)
  "figure" — one chunk per figure: description + label list
  "table"  — table description block

Token budget (approximate — 1 token ≈ 4 chars):
  MAX_TOKENS   = 800  → MAX_CHARS   = 3200
  OVERLAP_TOKENS = 50 → OVERLAP_CHARS = 200

Each chunk carries:
  - chunk_type
  - section_heading  (from structured.section_title)
  - page_number
  - text             (the actual chunk text)
  - image_path       (set for figure chunks; None otherwise)
  - metadata         (dict with page_range, token_estimate, etc.)
"""

from dataclasses import dataclass, field

# ── Token / character budget ──────────────────────────────────────────────────

MAX_CHARS = 3200      # ~800 tokens
OVERLAP_CHARS = 200   # ~50 tokens

# Minimum chars before we bother emitting a text chunk
MIN_CHARS = 40


# ── Dataclass ─────────────────────────────────────────────────────────────────

@dataclass
class Chunk:
    chunk_type: str          # "text" | "steps" | "figure" | "table"
    section_heading: str
    page_number: int
    text: str
    image_path: str | None = None
    metadata: dict = field(default_factory=dict)


# ── Text splitter (character-level with overlap) ──────────────────────────────

def _split_text(text: str) -> list[str]:
    """
    Split text into segments of at most MAX_CHARS chars.
    Adjacent segments overlap by OVERLAP_CHARS chars.
    If text fits in one segment it is returned as-is.
    """
    text = text.strip()
    if not text:
        return []
    if len(text) <= MAX_CHARS:
        return [text]

    segments: list[str] = []
    start = 0
    while start < len(text):
        end = start + MAX_CHARS
        segment = text[start:end].strip()
        if len(segment) >= MIN_CHARS:
            segments.append(segment)
        if end >= len(text):
            break
        start = end - OVERLAP_CHARS  # back-track for overlap

    return segments if segments else [text[:MAX_CHARS]]


# ── Per-page chunk builder ────────────────────────────────────────────────────

def _pick_image_path(page_data: dict, fig_index: int | None = None) -> str | None:
    """
    Return the image_path to attach to a figure chunk.
    Priority: screenshot (full-page context) > embedded image.
    """
    if fig_index is not None and page_data.get("image_paths"):
        paths = page_data["image_paths"]
        if fig_index < len(paths):
            return paths[fig_index]
        return paths[0]
    return page_data.get("screenshot_path") or (
        page_data["image_paths"][0] if page_data.get("image_paths") else None
    )


def chunks_for_page(page_data: dict) -> list[Chunk]:
    """
    Produce all chunks for a single page.

    Order within the page:
      1. text chunk(s) from raw_text
      2. steps chunk (if any steps)
      3. figure chunks (one per figure)
      4. table chunk (if has_table)
    """
    structured = page_data.get("structured", {})
    page_number = page_data["page_number"]
    section_heading = structured.get("section_title") or "Untitled"
    page_type = structured.get("page_type", "other")

    chunks: list[Chunk] = []

    # ── 1. Raw text ───────────────────────────────────────────────────────────
    raw_text = page_data.get("raw_text", "").strip()
    if raw_text and len(raw_text) >= MIN_CHARS:
        for i, segment in enumerate(_split_text(raw_text)):
            chunks.append(Chunk(
                chunk_type="text",
                section_heading=section_heading,
                page_number=page_number,
                text=segment,
                image_path=None,
                metadata={
                    "page_type": page_type,
                    "split_index": i,
                    "token_estimate": len(segment) // 4,
                },
            ))

    # ── 2. Steps block ────────────────────────────────────────────────────────
    steps = structured.get("steps") or []
    if steps:
        steps_text = "\n".join(steps)
        chunks.append(Chunk(
            chunk_type="steps",
            section_heading=section_heading,
            page_number=page_number,
            text=steps_text,
            image_path=None,
            metadata={
                "page_type": page_type,
                "step_count": len(steps),
                "token_estimate": len(steps_text) // 4,
            },
        ))

    # ── 3. Figure chunks ──────────────────────────────────────────────────────
    figures = structured.get("figures") or []
    for fig_idx, fig in enumerate(figures):
        description = fig.get("description", "").strip()
        labels = fig.get("labels") or []
        figure_id = fig.get("figure_id", f"fig_{page_number}_{fig_idx + 1}")

        if not description:
            continue

        text_parts = [f"Figure {figure_id}: {description}"]
        if labels:
            text_parts.append(f"Labels: {', '.join(labels)}")
        fig_text = "\n".join(text_parts)

        img_path = _pick_image_path(page_data, fig_idx)

        chunks.append(Chunk(
            chunk_type="figure",
            section_heading=section_heading,
            page_number=page_number,
            text=fig_text,
            image_path=img_path,
            metadata={
                "figure_id": figure_id,
                "label_count": len(labels),
                "page_type": page_type,
                "token_estimate": len(fig_text) // 4,
            },
        ))

    # ── 4. Table chunk ────────────────────────────────────────────────────────
    if structured.get("has_table") and structured.get("table_description"):
        table_desc = structured["table_description"].strip()
        chunks.append(Chunk(
            chunk_type="table",
            section_heading=section_heading,
            page_number=page_number,
            text=f"Table: {table_desc}",
            image_path=None,
            metadata={
                "page_type": page_type,
                "token_estimate": len(table_desc) // 4,
            },
        ))

    return chunks

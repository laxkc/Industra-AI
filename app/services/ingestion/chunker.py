"""
Phase 4 — Chunking.

Converts Phase 2 structured page data into retrieval-ready chunks.

Chunk types
-----------
  "text"                  — narrative / descriptive raw text (split if > MAX_CHARS)
  "steps"                 — all procedural steps on a page (kept atomic, never split)
  "figure"                — one chunk per figure: description + label list
  "table"                 — legacy table_description one-liner (kept for back-compat)
  "table_troubleshooting" — one chunk per ROW in a troubleshooting table
                            (problem + causes + solutions — atomic retrieval unit)
  "table_spec"            — one chunk per logical specs / settings table
                            (headers + rows, preserved verbatim, never split)
  "warning"               — one chunk per safety callout, verbatim

The new chunk types are emitted only when Phase 2 populates the corresponding
structured objects:

    structured["table_rows"]       → table_troubleshooting
    structured["tables"]           → table_spec
    structured["warnings"]         → warning

If those keys are missing (e.g. legacy pages structured before the Phase-2
prompt upgrade) the chunker falls back to the old ``table_description``
code path so existing deployments keep working during the migration.

Token budget (approximate — 1 token ≈ 4 chars):
  MAX_TOKENS   = 800  → MAX_CHARS   = 3200
  OVERLAP_TOKENS = 50 → OVERLAP_CHARS = 200

Each chunk carries:
  - chunk_type
  - section_heading  (from structured.section_title)
  - page_number
  - text             (the actual chunk text)
  - image_path       (set for figure chunks; None otherwise)
  - metadata         (dict with page_type, token_estimate, plus type-specific fields)
"""

from dataclasses import dataclass, field

# ── Token / character budget ──────────────────────────────────────────────────

MAX_CHARS = 3200      # ~800 tokens
OVERLAP_CHARS = 200   # ~50 tokens

# Minimum chars before we bother emitting a text chunk
MIN_CHARS = 40

# ── Chunk-type constants ──────────────────────────────────────────────────────
# Centralised so callers (tests, retrieval filters, Weaviate schema) share one truth.

CHUNK_TEXT                  = "text"
CHUNK_STEPS                 = "steps"
CHUNK_FIGURE                = "figure"
CHUNK_TABLE                 = "table"  # legacy one-liner table_description
CHUNK_TABLE_TROUBLESHOOTING = "table_troubleshooting"
CHUNK_TABLE_SPEC            = "table_spec"
CHUNK_WARNING               = "warning"

ALL_CHUNK_TYPES: frozenset[str] = frozenset({
    CHUNK_TEXT,
    CHUNK_STEPS,
    CHUNK_FIGURE,
    CHUNK_TABLE,
    CHUNK_TABLE_TROUBLESHOOTING,
    CHUNK_TABLE_SPEC,
    CHUNK_WARNING,
})


# ── Dataclass ─────────────────────────────────────────────────────────────────

@dataclass
class Chunk:
    chunk_type: str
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


def _format_troubleshooting_row(row: dict) -> str:
    """
    Render one troubleshooting row as compact, retrieval-friendly text.

    Input schema (from table_extractor):
        { "problem": str,
          "causes":   [str, ...],
          "solutions":[str, ...] }
    """
    parts = []
    problem = (row.get("problem") or "").strip()
    if problem:
        parts.append(f"Problem: {problem}")
    causes = [c for c in (row.get("causes") or []) if c and c.strip()]
    if causes:
        parts.append("Possible causes: " + "; ".join(c.strip() for c in causes))
    solutions = [s for s in (row.get("solutions") or []) if s and s.strip()]
    if solutions:
        parts.append("Solutions: " + "; ".join(s.strip() for s in solutions))
    return "\n".join(parts)


def _format_spec_table(table: dict) -> str:
    """
    Render a specs/settings table as retrieval text.

    Input schema (from table_extractor):
        { "caption":  str | None,
          "headers":  [str, ...],
          "rows":     [{"col_name": value, ...}, ...],
          "notes":    str | None }

    The text preserves column names so lexical search can match
    "voltage", "amperage", etc. literally.
    """
    lines: list[str] = []
    caption = (table.get("caption") or "").strip()
    if caption:
        lines.append(f"Table: {caption}")

    headers = [str(h).strip() for h in (table.get("headers") or []) if h]
    rows = table.get("rows") or []

    if headers:
        lines.append("Columns: " + ", ".join(headers))

    for row in rows:
        if not isinstance(row, dict):
            continue
        # Preserve insertion order; caller controls it
        kv = "; ".join(
            f"{k}: {v}" for k, v in row.items()
            if v not in (None, "") and str(v).strip() != ""
        )
        if kv:
            lines.append(kv)

    notes = (table.get("notes") or "").strip()
    if notes:
        lines.append(f"Notes: {notes}")

    return "\n".join(lines)


def chunks_for_page(page_data: dict) -> list[Chunk]:
    """
    Produce all chunks for a single page.

    Order within the page:
      1. text chunk(s) from raw_text
      2. steps chunk (if any steps)
      3. figure chunks (one per figure)
      4. table_troubleshooting chunks (one per row in any troubleshooting matrix)
      5. table_spec chunks (one per specs/settings table)
      6. warning chunks (one per safety callout)
      7. legacy table chunk (only if the new structured.tables[] is empty AND
         has_table + table_description exist — back-compat for pre-v2 pages)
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
                chunk_type=CHUNK_TEXT,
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
            chunk_type=CHUNK_STEPS,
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
            chunk_type=CHUNK_FIGURE,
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

    # ── 4. Troubleshooting rows (one chunk per row) ───────────────────────────
    table_rows = structured.get("table_rows") or []
    for row_idx, row in enumerate(table_rows):
        if not isinstance(row, dict):
            continue
        row_text = _format_troubleshooting_row(row)
        if len(row_text.strip()) < MIN_CHARS:
            continue
        chunks.append(Chunk(
            chunk_type=CHUNK_TABLE_TROUBLESHOOTING,
            section_heading=section_heading,
            page_number=page_number,
            text=row_text,
            image_path=None,
            metadata={
                "page_type": page_type,
                "row_index": row_idx,
                "table_id": row.get("table_id"),
                "problem": (row.get("problem") or "").strip()[:120],
                "token_estimate": len(row_text) // 4,
            },
        ))

    # ── 5. Specs / settings tables (one chunk per table) ──────────────────────
    tables = structured.get("tables") or []
    for table_idx, table in enumerate(tables):
        if not isinstance(table, dict):
            continue
        table_type = (table.get("table_type") or "specs").strip().lower()
        # Skip troubleshooting tables here — they're already emitted row-by-row above
        if table_type == "troubleshooting":
            continue
        table_text = _format_spec_table(table)
        if len(table_text.strip()) < MIN_CHARS:
            continue
        chunks.append(Chunk(
            chunk_type=CHUNK_TABLE_SPEC,
            section_heading=section_heading,
            page_number=page_number,
            text=table_text,
            image_path=None,
            metadata={
                "page_type": page_type,
                "table_index": table_idx,
                "table_id": table.get("table_id"),
                "table_type": table_type,
                "header_count": len(table.get("headers") or []),
                "row_count": len(table.get("rows") or []),
                "token_estimate": len(table_text) // 4,
            },
        ))

    # ── 6. Safety / warning callouts (one chunk per callout, verbatim) ────────
    warnings = structured.get("warnings") or []
    for w_idx, warn in enumerate(warnings):
        if isinstance(warn, str):
            text = warn.strip()
            severity = "warning"
        elif isinstance(warn, dict):
            text = (warn.get("text") or "").strip()
            severity = (warn.get("severity") or "warning").lower()
        else:
            continue
        if len(text) < MIN_CHARS:
            continue
        chunks.append(Chunk(
            chunk_type=CHUNK_WARNING,
            section_heading=section_heading,
            page_number=page_number,
            text=text,  # verbatim — never paraphrased
            image_path=None,
            metadata={
                "page_type": page_type,
                "warning_index": w_idx,
                "severity": severity,
                "token_estimate": len(text) // 4,
            },
        ))

    # ── 7. Legacy one-liner table chunk (back-compat only) ────────────────────
    # Emit only when the new structured.tables[] list is empty so we don't
    # duplicate content for upgraded pages.
    if not tables and structured.get("has_table") and structured.get("table_description"):
        table_desc = structured["table_description"].strip()
        chunks.append(Chunk(
            chunk_type=CHUNK_TABLE,
            section_heading=section_heading,
            page_number=page_number,
            text=f"Table: {table_desc}",
            image_path=None,
            metadata={
                "page_type": page_type,
                "token_estimate": len(table_desc) // 4,
                "legacy_fallback": True,
            },
        ))

    return chunks

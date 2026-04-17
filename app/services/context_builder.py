"""
Phase 8 — Context Builder.

Transforms a ranked list of RetrievalResults (from Phase 7 hybrid retrieval)
into a clean, bounded, Claude-ready context string.

Pipeline:
  1. Filter  — drop low-score and near-empty chunks
  2. Dedup   — cap at MAX_PER_SECTION chunks per section (priority: steps > figure > text > table)
  3. Sort    — ascending page_number (document order, not relevance order)
  4. Budget  — stop accumulating once MAX_CONTEXT_CHARS is reached
  5. Format  — structured markdown: section headers → page sub-headers → text → steps → figures

Output: Context dataclass consumed by Phase 9 (Claude Answering) and
        Phase 10 (Multimodal — image_paths list).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import groupby

from app.services.retrieval.hybrid import RetrievalResult

# ── Budget constants ──────────────────────────────────────────────────────────

MAX_CONTEXT_CHARS  = 32_000   # ~8 000 tokens — Claude Haiku handles 200K context,
                               # 32 K gives rich context without inflating cost.
MIN_RRF_SCORE      = 0.005    # below this the chunk is unlikely to help
MIN_TEXT_LEN       = 30       # skip near-empty chunks (nav breadcrumbs, etc.)
MAX_PER_SECTION    = 20       # max chunks kept per section heading after dedup.
                               # Set high so the token BUDGET is the only real gate.
                               # A low cap (e.g. 3) is catastrophic when many pages
                               # have section_title=null and all land in "Untitled" —
                               # the entire manual would collapse to 3 chunks.
CHUNK_HEADER_CHARS = 80       # estimated overhead per chunk (header + newlines)

# Chunk-type priority for within-section dedup (higher = keep first)
_TYPE_PRIORITY = {"steps": 4, "figure": 3, "text": 2, "table": 1}


# ── Output dataclass ──────────────────────────────────────────────────────────

@dataclass
class Context:
    text: str                              # full markdown string for Claude
    chunks_used: list[str] = field(default_factory=list)      # chunk_ids (page order)
    pages_referenced: list[int] = field(default_factory=list) # sorted unique pages
    image_paths: list[str] = field(default_factory=list)      # for Phase 10 vision
    section_headings: list[str] = field(default_factory=list) # for answer references
    token_estimate: int = 0
    was_truncated: bool = False


# ── Step 1: Filter ────────────────────────────────────────────────────────────

def _filter(results: list[RetrievalResult]) -> list[RetrievalResult]:
    """Drop low-score and near-empty chunks."""
    return [
        r for r in results
        if r.rrf_score >= MIN_RRF_SCORE and len(r.text.strip()) >= MIN_TEXT_LEN
    ]


# ── Step 2: Per-section deduplication ────────────────────────────────────────

def _dedup(results: list[RetrievalResult]) -> list[RetrievalResult]:
    """
    Cap at MAX_PER_SECTION chunks per section heading.

    Within a section, sort by type priority (steps > figure > text > table),
    then by RRF score.  Always keep ALL steps chunks — they are usually
    unique and essential for procedural answers.
    """
    from collections import defaultdict

    by_section: dict[str, list[RetrievalResult]] = defaultdict(list)
    for r in results:
        by_section[r.section_heading].append(r)

    kept: list[RetrievalResult] = []
    for heading, group in by_section.items():
        # Sort by priority then by score (both descending)
        group.sort(
            key=lambda r: (_TYPE_PRIORITY.get(r.chunk_type, 0), r.rrf_score),
            reverse=True,
        )
        # Always include steps; cap others
        steps   = [r for r in group if r.chunk_type == "steps"]
        others  = [r for r in group if r.chunk_type != "steps"]

        # How many non-steps slots do we have?
        slots = max(0, MAX_PER_SECTION - len(steps))
        kept.extend(steps)
        kept.extend(others[:slots])

    return kept


# ── Step 3: Relevance-first, then page-order sort ────────────────────────────

def _sort_chunks(results: list[RetrievalResult]) -> list[RetrievalResult]:
    """
    Three-level sort that keeps the most answer-relevant content first so the
    budget pass always includes the highest-value chunks:

      1. Section's maximum RRF score — descending (most relevant section first).
      2. Chunk's own RRF score — descending within the section.
         Critical for "Untitled" sections: when many pages lack a section_title
         they all land here, so individual RRF score is the only relevance signal.
         (Old behaviour: page_number ascending — caused cover/TOC pages at p1–p5
          to crowd out spec pages at p18–p29 that the retriever actually wanted.)
      3. Chunk-type priority — steps > figure > text > table (tiebreaker).
    """
    from collections import defaultdict

    section_max_score: dict[str, float] = defaultdict(float)
    for r in results:
        section_max_score[r.section_heading] = max(
            section_max_score[r.section_heading], r.rrf_score
        )

    return sorted(
        results,
        key=lambda r: (
            -section_max_score[r.section_heading],  # 1. best section first
            -r.rrf_score,                            # 2. most relevant chunk first
            -_TYPE_PRIORITY.get(r.chunk_type, 0),   # 3. steps > figure > text > table
        ),
    )


# ── Step 4: Token budget pass ─────────────────────────────────────────────────

def _apply_budget(
    results: list[RetrievalResult],
) -> tuple[list[RetrievalResult], bool]:
    """
    Walk through page-sorted results and stop when MAX_CONTEXT_CHARS is reached.
    Returns (included_results, was_truncated).
    """
    included: list[RetrievalResult] = []
    total = 0
    for r in results:
        cost = len(r.text) + CHUNK_HEADER_CHARS
        if total + cost > MAX_CONTEXT_CHARS:
            return included, True
        included.append(r)
        total += cost
    return included, False


# ── Step 5: Markdown formatter ────────────────────────────────────────────────

def _page_type_tag(chunk_type: str) -> str:
    labels = {"steps": "Procedural", "figure": "Diagram", "text": "Content", "table": "Table"}
    return labels.get(chunk_type, chunk_type.capitalize())


def _format_chunk(r: RetrievalResult) -> str:
    """Format a single chunk as markdown."""
    lines: list[str] = []

    if r.chunk_type == "steps":
        lines.append("**Steps:**")
        lines.append(r.text)

    elif r.chunk_type == "figure":
        # Already formatted as "Figure fig_X_Y: description\nLabels: ..."
        lines.append(r.text)

    elif r.chunk_type == "table":
        lines.append(r.text)

    else:  # text
        lines.append(r.text)

    return "\n".join(lines)


def _format_context(chunks: list[RetrievalResult]) -> str:
    """
    Build the full context string grouped by section → page.

    Structure:
      ## Section Heading  (Pages X–Y)
      ### Page N
      [chunk content]
      ---
    """
    if not chunks:
        return "(No relevant context found.)"

    lines: list[str] = []

    # Group by section_heading (preserving page order within each section)
    # We walk in page order, so we track the current section to emit headers
    current_section: str | None = None
    current_page: int | None = None

    # Pre-compute page range per section for the section header
    section_page_range: dict[str, tuple[int, int]] = {}
    for c in chunks:
        h = c.section_heading
        if h not in section_page_range:
            section_page_range[h] = (c.page_number, c.page_number)
        else:
            lo, hi = section_page_range[h]
            section_page_range[h] = (min(lo, c.page_number), max(hi, c.page_number))

    for i, chunk in enumerate(chunks):
        sec = chunk.section_heading
        pg  = chunk.page_number

        # Section header
        if sec != current_section:
            if current_section is not None:
                lines.append("")
            lo, hi = section_page_range[sec]
            page_label = f"Page {lo}" if lo == hi else f"Pages {lo}–{hi}"
            lines.append(f"## {sec}  ({page_label})")
            lines.append("")
            current_section = sec
            current_page = None  # force page sub-header on first chunk

        # Page sub-header
        if pg != current_page:
            lines.append(f"### Page {pg}  [{_page_type_tag(chunk.chunk_type)}]")
            lines.append("")
            current_page = pg

        # Chunk content
        lines.append(_format_chunk(chunk))
        lines.append("")

        # Separator between chunks on the same page (not after the last one)
        if i < len(chunks) - 1 and chunks[i + 1].page_number == pg:
            pass  # no separator needed within a page
        elif i < len(chunks) - 1:
            lines.append("---")
            lines.append("")

    return "\n".join(lines).strip()


# ── Public API ────────────────────────────────────────────────────────────────

def build_context(
    results: list[RetrievalResult],
    max_context_chars: int = MAX_CONTEXT_CHARS,
) -> Context:
    """
    Transform retrieval results into a Claude-ready context.

    Steps: filter → dedup → page-sort → budget → format.
    """
    # 1. Filter
    filtered = _filter(results)

    # 2. Deduplicate per section
    deduped = _dedup(filtered)

    # 3. Sort: most-relevant section first, page-order within section
    sorted_chunks = _sort_chunks(deduped)

    # 4. Token budget
    included, was_truncated = _apply_budget(sorted_chunks)

    # 5. Collect metadata
    chunks_used      = [r.chunk_id for r in included]
    pages_referenced = sorted({r.page_number for r in included})
    image_paths      = [r.image_path for r in included if r.image_path]
    section_headings = list(dict.fromkeys(r.section_heading for r in included))

    # 6. Format
    context_text = _format_context(included)
    token_estimate = len(context_text) // 4

    return Context(
        text=context_text,
        chunks_used=chunks_used,
        pages_referenced=pages_referenced,
        image_paths=image_paths,
        section_headings=section_headings,
        token_estimate=token_estimate,
        was_truncated=was_truncated,
    )

"""Phase Z-9 — setup-spec extractor.

Parses ordered-step narrative from retrieved chunks into the fields
a :class:`SetupSpec` needs:

  * a list of steps (``step_no``, ``label``, ``depends_on``, ``ref``)

Unlike the connection extractor, there's no data-layer tool to lean
on — the signal comes from narrative patterns in the manual's
chunks.  The three-layer stack degenerates to:

  * Layer 1 (pattern) — regex for enumerated markers
    (``"1."``, ``"Step 2"``, ``"First,"``, ``"Finally"``);
  * Layer 3 (anchor) — the chunk the marker was found in IS the
    grounding ref.  No separate anchor pass needed.

Keyword layer is a no-op here: "step 3" doesn't have interesting
synonyms.

Output caps + rejections:
  * ≥ 3 steps required (schema rejects fewer);
  * ≤ 8 steps emitted (busier specs render to unreadable graphs);
  * labels trimmed to ≤ 8 words to match the schema's word cap.

No I/O.  Caller passes chunks; we return structured extractions.
"""

from __future__ import annotations

import re
from typing import Iterable

from app.agents._extractors import (
    PATTERN_CONFIDENCE,
    CombinedField,
    ExtractedField,
    combine_extractions,
)
from app.schemas.diagram_spec import GroundingRef


_MAX_STEPS: int = 8
_MAX_LABEL_WORDS: int = 8


# ── Step-marker patterns ───────────────────────────────────────────────────
# Each pattern captures (step_no, label_body).  Ordered roughly most-
# specific first so "Step 1" beats a bare "1." in the same chunk.

_ENUMERATED_STEP_RE = re.compile(
    r"(?:^|\n|\s)"
    r"(?:Step\s+(\d{1,2})|(\d{1,2})[\.\)])"
    r"\s+"
    r"([A-Za-z][^\n.!?]{2,120}[.!?]?)",
)

# Ordinal leaders — "First, ...", "Next, ...", "Then, ...", "Finally, ..."
# map to implicit step numbers by order of appearance.
_ORDINAL_LEADERS: tuple[tuple[str, str], ...] = (
    ("first",    r"\bFirst[,:\s]+([A-Za-z][^\n.!?]{2,120}[.!?]?)"),
    ("second",   r"\b(?:Second|Next)[,:\s]+([A-Za-z][^\n.!?]{2,120}[.!?]?)"),
    ("third",    r"\bThird[,:\s]+([A-Za-z][^\n.!?]{2,120}[.!?]?)"),
    ("then",     r"\bThen[,:\s]+([A-Za-z][^\n.!?]{2,120}[.!?]?)"),
    ("finally",  r"\bFinally[,:\s]+([A-Za-z][^\n.!?]{2,120}[.!?]?)"),
)

_ORDINAL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (name, re.compile(pat)) for name, pat in _ORDINAL_LEADERS
]


# ── Helpers ────────────────────────────────────────────────────────────────

def _trim_label(text: str) -> str:
    """Truncate a step label to ``_MAX_LABEL_WORDS`` words + normalise
    whitespace.  The schema rejects longer labels, so we enforce the
    cap at extraction time."""
    # Strip trailing punctuation so labels like "Plug in welder." show as "Plug in welder".
    cleaned = re.sub(r"[.!?,;:]+\s*$", "", text.strip())
    words = cleaned.split()
    if len(words) > _MAX_LABEL_WORDS:
        words = words[:_MAX_LABEL_WORDS]
    return " ".join(words)


def _dedupe_by_label(
    items: list[tuple[int, str, GroundingRef]],
) -> list[tuple[int, str, GroundingRef]]:
    """Drop identical labels that appear twice (e.g. the same chunk
    is retrieved via two tools).  Preserves first occurrence."""
    seen: set[str] = set()
    out: list[tuple[int, str, GroundingRef]] = []
    for step_no, label, ref in items:
        key = label.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append((step_no, label, ref))
    return out


# ── Per-chunk extractor ────────────────────────────────────────────────────

def _extract_from_chunk(
    text: str, *, chunk_id: str, page: int | None,
    section: str | None,
) -> list[tuple[int, str, GroundingRef]]:
    """Pull numbered/ordinal step candidates from one chunk's text.

    Returns list of ``(step_no, label, ref)`` tuples.  ``step_no`` for
    enumerated markers comes directly from the regex match; for
    ordinal leaders we use the leader's ordinal position (first=1,
    second=2, third=3, then=appends, finally=last).
    """
    ref = GroundingRef(
        page=page, section=section, chunk_id=chunk_id,
    )
    out: list[tuple[int, str, GroundingRef]] = []

    # Enumerated markers: "Step 1", "1.", "2)".
    for m in _ENUMERATED_STEP_RE.finditer(text):
        # Group 1 = "Step <n>" form; group 2 = "<n>." form.
        num_str = m.group(1) or m.group(2)
        try:
            step_no = int(num_str)
        except (TypeError, ValueError):
            continue
        if not (1 <= step_no <= 20):
            continue
        label = _trim_label(m.group(3))
        if not label:
            continue
        out.append((step_no, label, ref))

    # Ordinal leaders — only used when no enumerated markers fired.
    # Mixing the two in one chunk courts duplicate / conflicting
    # step_no assignments.
    if not out:
        ord_number = 0
        for name, pat in _ORDINAL_PATTERNS:
            m = pat.search(text)
            if not m:
                continue
            if name == "first":   step_no = 1
            elif name == "second": step_no = 2
            elif name == "third":  step_no = 3
            else:
                # "Then" / "Finally" append in source order, starting
                # from whichever step_no hasn't been claimed yet.
                ord_number += 1
                step_no = max(
                    (s for s, *_rest in out), default=0,
                ) + 1 if out else (3 + ord_number)
            label = _trim_label(m.group(1))
            if not label:
                continue
            out.append((step_no, label, ref))

    return out


# ── Public entry points ────────────────────────────────────────────────────

def extract_setup_steps(chunks: Iterable) -> list[tuple[int, str, GroundingRef]]:
    """Scan every chunk's text and return a deduplicated, sorted
    list of ``(step_no, label, ref)`` tuples.

    Renumbers steps so the final list is contiguous (1..N) even when
    the source chunks use skipped numbers.  The schema rejects
    non-contiguous specs, so we normalise here.
    """
    all_candidates: list[tuple[int, str, GroundingRef]] = []
    for c in chunks or []:
        text = getattr(c, "text", "") or ""
        if not text:
            continue
        all_candidates.extend(_extract_from_chunk(
            text,
            chunk_id=getattr(c, "chunk_id", None),
            page=getattr(c, "page_number", None),
            section=getattr(c, "section_heading", None),
        ))

    # Sort by declared step_no first, then dedupe by label, then
    # renumber to contiguous 1..N.
    all_candidates.sort(key=lambda t: (t[0], t[1].lower()))
    deduped = _dedupe_by_label(all_candidates)
    capped = deduped[:_MAX_STEPS]
    renumbered: list[tuple[int, str, GroundingRef]] = [
        (i + 1, label, ref) for i, (_orig, label, ref) in enumerate(capped)
    ]
    return renumbered


def extract_setup_signals(question: str, evidence) -> CombinedField | None:
    """One-shot entry point returning a single CombinedField whose
    value is the list of step tuples.  The builder wraps this in
    SetupSpec.  ``question`` is currently unused — reserved for a
    future layer that narrows step extraction to steps matching the
    query's process/material tokens."""
    _ = question  # reserved for future per-process filtering
    chunks = getattr(evidence, "chunks", []) if evidence is not None else []
    steps = extract_setup_steps(chunks)
    if not steps:
        return None

    # Emit as a single ExtractedField (pattern layer, since every
    # step came from an explicit marker regex).  The combiner is a
    # no-op for this one-field case but we use it for shape-consistency
    # with the connection extractor.
    field = ExtractedField(
        key="steps",
        value=steps,
        layer="pattern",
        confidence=PATTERN_CONFIDENCE,
        grounding_ref=steps[0][2] if steps else None,
    )
    combined = combine_extractions([field])
    return combined.get("steps")


__all__ = [
    "extract_setup_signals",
    "extract_setup_steps",
]

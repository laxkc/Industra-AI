"""Phase Z-10 — technique-spec extractor.

Three parallel extraction paths, ANY of which produces a valid
:class:`TechniqueSpec`:

  * **numeric** — angle / travel-speed / stickout / arc-length
    values from the question text or retrieved chunks;
  * **direction** — push / drag / uphill / downhill (vocabulary
    layer maps the synonyms);
  * **motion** — weave / stringer / oscillate.

This is the key difference from v1: the technique path does NOT
require a numeric.  "Push vs drag?" passes on direction alone;
"Weave or stringer?" passes on motion alone.  v1's numeric-only
path rejected both.

Layer stack per path:
  * pattern — regex for literal tokens;
  * keyword — vocabulary (for direction + motion);
  * anchor  — chunk / data-hit text scan.

No I/O.  Caller passes the question + evidence; we return one
:class:`CombinedField` per path that fired.
"""

from __future__ import annotations

import re

from app.agents._extractors import (
    ANCHOR_CONFIDENCE,
    KEYWORD_CONFIDENCE,
    PATTERN_CONFIDENCE,
    CombinedField,
    ExtractedField,
    combine_extractions,
)
from app.agents._extractors import vocabulary as _vc
from app.schemas.diagram_spec import GroundingRef


# ── Numeric patterns ───────────────────────────────────────────────────────
# Capture shape: (value_str, unit_str).  We post-process into a
# quantity bucket (angle / travel_speed / stickout / arc_length).

_ANGLE_RE = re.compile(
    r"(?P<val>\d{1,3}(?:\.\d+)?)\s*(?P<unit>°|degrees?|deg)",
    re.I,
)

_TRAVEL_SPEED_RE = re.compile(
    r"(?P<val>\d{1,3}(?:\.\d+)?)\s*(?P<unit>ipm|in/min|mm/s|mm/sec)",
    re.I,
)

_STICKOUT_RE = re.compile(
    r"(?P<val>\d{1,2}(?:\.\d+)?)\s*(?P<unit>[\"”]|in|inch(?:es)?)"
    r"\s+(?:stick[- ]?out|extension)",
    re.I,
)


# ── Helpers ────────────────────────────────────────────────────────────────

def _normalise_unit(quantity: str, raw: str) -> str:
    """Map free-form unit tokens to the canonical form the spec uses."""
    u = raw.strip().lower()
    if quantity == "angle":
        return "deg"
    if quantity == "travel_speed":
        if u in ("ipm", "in/min"):
            return "ipm"
        return "mm/s"
    if quantity == "stickout":
        if u in ('"', "”", "in", "inch", "inches"):
            return "in"
        return u or "in"
    return u


def _chunk_index(chunks) -> list:
    return [
        {
            "chunk_id": getattr(c, "chunk_id", None),
            "page":     getattr(c, "page_number", None),
            "section":  getattr(c, "section_heading", None),
            "text":     getattr(c, "text", "") or "",
        }
        for c in (chunks or [])
    ]


def _anchor_in_chunks(needle: str, chunks_idx: list) -> GroundingRef | None:
    n = needle.lower()
    for c in chunks_idx:
        if n in c["text"].lower():
            return GroundingRef(
                page=c["page"], section=c["section"], chunk_id=c["chunk_id"],
            )
    return None


# ── Numeric path ───────────────────────────────────────────────────────────

def _match_numerics(text: str) -> list[tuple[str, float, str, str]]:
    """Return ``(quantity, value, unit, raw_span)`` for every
    numeric-with-unit match in ``text``.  ``raw_span`` is the
    verbatim substring so the anchor layer can correlate to a
    chunk."""
    out: list[tuple[str, float, str, str]] = []
    for m in _ANGLE_RE.finditer(text):
        val = float(m.group("val"))
        raw = m.group(0)
        out.append(("angle", val, _normalise_unit("angle", m.group("unit")), raw))
    for m in _TRAVEL_SPEED_RE.finditer(text):
        val = float(m.group("val"))
        raw = m.group(0)
        out.append(("travel_speed", val,
                    _normalise_unit("travel_speed", m.group("unit")), raw))
    for m in _STICKOUT_RE.finditer(text):
        val = float(m.group("val"))
        raw = m.group(0)
        out.append(("stickout", val,
                    _normalise_unit("stickout", m.group("unit")), raw))
    return out


def extract_technique_numerics(
    question: str, chunks,
) -> list[dict]:
    """Return a list of numeric records the builder can convert into
    ``Numeric`` spec entries.  Each record is
    ``{quantity, value, unit, ref, confidence}``.

    Precedence for grounding ref:
      1. Chunk that contains the same numeric span (strongest);
      2. No ref → numeric from question text alone (unanchored,
         will fail the grounding validator → spec rejected unless
         flag is off).
    """
    chunks_idx = _chunk_index(chunks)

    # Gather numerics from both the question and every chunk.  The
    # question-side gives us pattern-strength confidence; the
    # chunk-side provides the anchor.
    from_question = _match_numerics(question)
    from_chunks: list[tuple[str, float, str, str, GroundingRef]] = []
    for c in chunks_idx:
        for q, v, u, raw in _match_numerics(c["text"]):
            from_chunks.append((q, v, u, raw, GroundingRef(
                page=c["page"], section=c["section"], chunk_id=c["chunk_id"],
            )))

    records: list[dict] = []

    # Question-side numerics — anchor via chunk span if possible.
    for q, v, u, raw in from_question:
        ref = _anchor_in_chunks(raw, chunks_idx)
        conf = PATTERN_CONFIDENCE
        # Agreement bonus when the chunk side also caught it.
        if any(x[0] == q and x[1] == v for x in from_chunks):
            conf = min(PATTERN_CONFIDENCE + 0.10, 1.0)
        records.append({
            "quantity": q, "value": v, "unit": u,
            "ref": ref, "confidence": conf,
        })

    # Chunk-only numerics — no question-side match.  Pattern layer
    # on the chunk text alone (still deterministic extraction, so
    # pattern-strength).  These can't be "agreement" because the
    # question lacks them.
    seen_keys = {(r["quantity"], r["value"]) for r in records}
    for q, v, u, raw, ref in from_chunks:
        if (q, v) in seen_keys:
            continue
        records.append({
            "quantity": q, "value": v, "unit": u,
            "ref": ref, "confidence": PATTERN_CONFIDENCE,
        })

    return records


# ── Direction / motion paths (vocabulary-driven) ───────────────────────────

def _extract_category_field(
    question: str, chunks, *, category: str, key: str,
) -> CombinedField | None:
    """Vocabulary-driven extractor shared by the direction + motion
    paths.  Pattern layer is not useful here (no domain regex beats
    the synonym map); we use keyword + anchor."""
    chunks_idx = _chunk_index(chunks)
    fields: list[ExtractedField] = []

    # Keyword on the question.
    for hit in _vc.canonicalize(question, categories=[category]):
        fields.append(ExtractedField(
            key=key, value=hit.canonical, layer="keyword",
            confidence=KEYWORD_CONFIDENCE, grounding_ref=None,
        ))

    # Anchor: keyword on chunk text.  Any canonical value found in a
    # chunk gives an anchor ref.
    for canonical in _vc.canonical_values(category):
        ref = _anchor_in_chunks(canonical, chunks_idx)
        if ref is not None:
            fields.append(ExtractedField(
                key=key, value=canonical, layer="anchor",
                confidence=ANCHOR_CONFIDENCE, grounding_ref=ref,
            ))

    # Keyword hits from the question + anchor by their canonical — so
    # "push" in the question AND "push" in a chunk get an agreement
    # bonus via the combiner.
    for hit in _vc.canonicalize(question, categories=[category]):
        ref = _anchor_in_chunks(hit.canonical, chunks_idx)
        if ref is not None:
            fields.append(ExtractedField(
                key=key, value=hit.canonical, layer="anchor",
                confidence=ANCHOR_CONFIDENCE, grounding_ref=ref,
            ))

    return combine_extractions(fields).get(key)


def extract_technique_direction(question: str, chunks) -> CombinedField | None:
    return _extract_category_field(
        question, chunks, category="direction", key="direction",
    )


def extract_technique_motion(question: str, chunks) -> CombinedField | None:
    return _extract_category_field(
        question, chunks, category="motion", key="motion",
    )


# ── Entry point ────────────────────────────────────────────────────────────

def extract_technique_signals(
    question: str, evidence,
) -> dict[str, object]:
    """One-shot extractor returning every signal the builder needs.

    Shape:
        {
          "numerics": list of {quantity, value, unit, ref, confidence},
          "direction": CombinedField | None,
          "motion":    CombinedField | None,
        }

    Any of the three may be absent / empty — the builder checks the
    any-of rule (at least one signal fires) before assembling a
    spec."""
    chunks = getattr(evidence, "chunks", []) if evidence is not None else []
    return {
        "numerics":  extract_technique_numerics(question, chunks),
        "direction": extract_technique_direction(question, chunks),
        "motion":    extract_technique_motion(question, chunks),
    }


__all__ = [
    "extract_technique_direction",
    "extract_technique_motion",
    "extract_technique_numerics",
    "extract_technique_signals",
]

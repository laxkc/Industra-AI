"""Phase Z-4 — connection-spec extractor.

Runs the three-layer stack (pattern / keyword / anchor) over a
turn's question text + retrieved evidence to produce the fields a
:class:`ConnectionSpec` needs:

  * ``process``          — MIG / TIG / Stick / Flux-core
  * ``polarity``         — DCEP / DCEN / AC  (sourced from a
    ``lookup_polarity`` data hit when present)
  * ``consumable``       — free-form hint like "7018" / "E71T-GS"
    (not required; used for the Connection's ``cable_type`` slot)

The builder in :mod:`app.agents.output_agent` composes the full
:class:`ConnectionSpec` from these signals — components /
connections / sockets are derived deterministically from the
process + polarity combination rather than extracted.

Confidence math
---------------
Each signal returns a :class:`CombinedField` whose confidence is
the combiner's weakest-link-safe value.  The builder folds all
three into the spec's overall ``confidence`` using
:func:`app.agents._extractors.overall_confidence`.

No I/O.  The builder passes in the turn's question + evidence; we
return pure structured extractions.
"""

from __future__ import annotations

import re
from typing import Iterable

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

# ── Patterns (Layer 1) ──────────────────────────────────────────────────────
# Pattern layer is the precision signal — regexes anchored on literal
# tokens.  When a pattern hits we're confident enough (0.90) to clear
# the render bar alone; the keyword layer then adds agreement bonus
# when the canonical forms match.

_POLARITY_RE = re.compile(
    r"\b(?:DCEP|DCEN|dc\s*reverse|dc\s*straight|electrode\s+(?:positive|negative))\b",
    re.I,
)

# Consumable hints — AWS/ISO-style stick rod + wire classes.  Narrow
# on purpose: adding too many variants pollutes the keyword layer
# and over-extracts from narrative chunks.
_CONSUMABLE_RE = re.compile(
    r"\b(?:"
    r"E\d{4}|"                  # E6010, E7018 (stick electrodes)
    r"E\d{2}[A-Z]+[-\w]*|"      # E71T-GS (flux-cored / ER70S-class)
    r"ER\d{2}\w+"               # ER70S-6 (MIG wires)
    r")\b",
)


# ── Helpers ────────────────────────────────────────────────────────────────

def _canonical_polarity(text: str) -> str | None:
    """Map a free-form polarity phrase to its canonical token."""
    t = text.lower()
    if "dcep" in t or "electrode positive" in t or "dc reverse" in t or "dc+" in t:
        return "DCEP"
    if "dcen" in t or "electrode negative" in t or "dc straight" in t or "dc-" in t:
        return "DCEN"
    if t.strip() == "ac" or "alternating current" in t:
        return "AC"
    return None


def _chunk_index(chunks: Iterable) -> list:
    """Convert Evidence.chunks into a lightweight index the anchor
    layer can scan."""
    return [
        {
            "chunk_id": getattr(c, "chunk_id", None),
            "page":     getattr(c, "page_number", None),
            "section":  getattr(c, "section_heading", None),
            "text":     getattr(c, "text", "") or "",
        }
        for c in (chunks or [])
    ]


def _locate_in_chunks(value: str, chunks_idx: list) -> GroundingRef | None:
    """Layer 3 anchor: find a chunk whose text contains ``value``
    (case-insensitive) and return its :class:`GroundingRef`."""
    needle = value.lower()
    for c in chunks_idx:
        if needle in c["text"].lower():
            return GroundingRef(
                page=c["page"],
                section=c["section"],
                chunk_id=c["chunk_id"],
            )
    return None


# ── Per-field extractors ───────────────────────────────────────────────────

def extract_process(question: str, chunks) -> CombinedField | None:
    """Return the detected process (MIG / TIG / Stick / Flux-core)
    or ``None`` when neither the question nor the evidence names one."""
    chunks_idx = _chunk_index(chunks)
    fields: list[ExtractedField] = []

    # Layer 2 — vocabulary keyword hits on the question text.
    for hit in _vc.canonicalize(question, categories=["process"]):
        fields.append(ExtractedField(
            key="process",
            value=hit.canonical,
            layer="keyword",
            confidence=KEYWORD_CONFIDENCE,
            grounding_ref=None,
        ))

    # Layer 3 — anchor: does the canonical process name show up in
    # any retrieved chunk?  That's weaker but still ground-worthy.
    for canonical in _vc.canonical_values("process"):
        ref = _locate_in_chunks(canonical, chunks_idx)
        if ref is not None:
            fields.append(ExtractedField(
                key="process",
                value=canonical,
                layer="anchor",
                confidence=ANCHOR_CONFIDENCE,
                grounding_ref=ref,
            ))

    # Also anchor any vocabulary synonym we found in layer 2 back to a
    # chunk — lets keyword + anchor agree when the manual uses the
    # same canonical term.
    for hit in _vc.canonicalize(question, categories=["process"]):
        ref = _locate_in_chunks(hit.canonical, chunks_idx)
        if ref is not None:
            fields.append(ExtractedField(
                key="process",
                value=hit.canonical,
                layer="anchor",
                confidence=ANCHOR_CONFIDENCE,
                grounding_ref=ref,
            ))

    combined = combine_extractions(fields)
    return combined.get("process")


def extract_polarity(question: str, data_hits) -> CombinedField | None:
    """Pull polarity from a ``lookup_polarity`` data-hit payload when
    present (strongest signal — tool-anchored) and cross-check against
    pattern / keyword hits on the question text."""
    fields: list[ExtractedField] = []

    # Layer 1 — explicit polarity tokens in the question.
    m = _POLARITY_RE.search(question)
    if m is not None:
        canonical = _canonical_polarity(m.group(0))
        if canonical is not None:
            fields.append(ExtractedField(
                key="polarity",
                value=canonical,
                layer="pattern",
                confidence=PATTERN_CONFIDENCE,
                grounding_ref=None,
            ))

    # Layer 2 — vocabulary keyword hit.
    for hit in _vc.canonicalize(question, categories=["polarity"]):
        fields.append(ExtractedField(
            key="polarity",
            value=hit.canonical,
            layer="keyword",
            confidence=KEYWORD_CONFIDENCE,
            grounding_ref=None,
        ))

    # Data tool hit — ``lookup_polarity`` is the authoritative source
    # of truth for polarity (a deterministic lookup in
    # polarity_matrix.json, not fuzzy text extraction).  Tag as the
    # "pattern" layer because its precision matches — anchor-strength
    # would under-count the data layer and leave specs degraded even
    # when the answer is definitive.
    for hit in (data_hits or []):
        if getattr(hit, "tool", None) != "lookup_polarity":
            continue
        payload = getattr(hit, "payload", None) or {}
        polarity = payload.get("polarity")
        if not polarity:
            continue
        pages = getattr(hit, "source_pages", None) or []
        ref = GroundingRef(
            tool="lookup_polarity",
            page=pages[0] if pages else None,
        )
        fields.append(ExtractedField(
            key="polarity",
            value=polarity,
            layer="pattern",
            confidence=PATTERN_CONFIDENCE,
            grounding_ref=ref,
        ))

    combined = combine_extractions(fields)
    return combined.get("polarity")


def extract_consumable(question: str, chunks) -> CombinedField | None:
    """Optional hint — AWS/ISO consumable class from the question or
    retrieved chunk text.  Used as ``Connection.cable_type``."""
    chunks_idx = _chunk_index(chunks)
    fields: list[ExtractedField] = []

    m = _CONSUMABLE_RE.search(question)
    if m is not None:
        val = m.group(0)
        ref = _locate_in_chunks(val, chunks_idx)
        fields.append(ExtractedField(
            key="consumable",
            value=val.upper(),
            layer="pattern",
            confidence=PATTERN_CONFIDENCE,
            grounding_ref=ref,
        ))

    combined = combine_extractions(fields)
    return combined.get("consumable")


def extract_connection_signals(
    question: str,
    evidence,
) -> dict[str, CombinedField]:
    """One-shot entry point — returns every signal the builder needs.

    Keys present in the returned dict:
      * ``process`` — when detected;
      * ``polarity`` — when a lookup_polarity hit OR explicit token fired;
      * ``consumable`` — when an AWS/ISO rod/wire class was mentioned.

    Missing keys mean the signal wasn't found.  The builder's
    confidence math takes ``None`` for absent required keys as 0.0.
    """
    chunks = getattr(evidence, "chunks", []) if evidence is not None else []
    data_hits = getattr(evidence, "data_hits", []) if evidence is not None else []

    out: dict[str, CombinedField] = {}
    p = extract_process(question, chunks)
    if p is not None:
        out["process"] = p
    pol = extract_polarity(question, data_hits)
    if pol is not None:
        out["polarity"] = pol
    cons = extract_consumable(question, chunks)
    if cons is not None:
        out["consumable"] = cons
    return out


__all__ = [
    "extract_connection_signals",
    "extract_consumable",
    "extract_polarity",
    "extract_process",
]

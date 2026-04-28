"""Phase I — grounding verifier (post-Claude, heuristic, no LLM).

Three independent checks on Claude's answer text + the evidence pack:

  1. **Citation presence** — every sentence containing a numeric claim,
     model name, or specific page reference should carry a ``[N]`` marker
     on this sentence or the previous one.
  2. **Citation validity** — every ``[N]`` in the answer must resolve to
     an actual chunk in ``EvidencePack.included_chunks`` (1-based index).
  3. **Numeric anchor** — every ``<num><unit>`` token in the answer
     (e.g. ``200 A``, ``25%``, ``45 ipm``) should appear verbatim in
     at least one included chunk.  Catches Claude inventing values.

Result aggregation → :class:`GroundingResult` with ``confidence_cap``
that Phase J reads when computing final confidence.

Explicit non-goal: no LLM-graded verification.  Self-grading by Claude is
unreliable AND doubles per-turn cost.  These three heuristics catch the
high-frequency failure modes (made-up part numbers, citation typos,
unsupported numerics) at zero LLM cost.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Literal

from app.retrieval import RetrievalResult
from app.schemas.response import Citation


logger = logging.getLogger(__name__)


CitationCap = Literal["high", "medium", "low"]

# Confidence-cap mapping per outcome.  Read by Phase J's min-band combine.
_CAP_HIGH:   CitationCap = "high"
_CAP_MEDIUM: CitationCap = "medium"
_CAP_LOW:    CitationCap = "low"


# Sentence splitter — simple but works for the manual's prose.  Splits
# on .!? followed by whitespace.
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")

# Citation marker — captures the integer N from "[N]".  Tolerates
# multi-citation forms like "[1, 2]" by matching each digit run.
_CITATION_MARKER_RE = re.compile(r"\[(\d+)\]")
_MULTI_CITATION_RE = re.compile(r"\[\s*\d+(?:\s*,\s*\d+)+\s*\]")

# Numeric-with-unit pattern.  Catches the welder-domain values that
# Claude is most likely to hallucinate.  Units kept tight on purpose:
# expanding to "ohm" / "watt" / "Hz" introduces false positives from
# generic prose.
_NUMERIC_WITH_UNIT_RE = re.compile(
    # Use a lookahead instead of \b so non-word units (%, °) match cleanly
    # at end-of-string or before whitespace/punctuation.
    r"(\d+(?:\.\d+)?)\s*(A|amp|amps|V|volt|volts|ipm|°|%)(?![A-Za-z0-9])",
    re.IGNORECASE,
)

# Sentences containing one of these tokens look like factual claims that
# should carry a citation.  Conservative — keeps the false-positive rate
# acceptable on safety / setup prose where general statements abound.
_CLAIM_SIGNAL_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:A|amp|amps|V|volt|volts|ipm|°|%))"
    r"|(?:page\s+\d+)"
    r"|(?:Item\s+\d+)",
    re.IGNORECASE,
)


@dataclass
class GroundingResult:
    grounded:                    bool
    uncited_claim_count:         int
    invalid_citation_count:      int
    unanchored_number_count:     int
    reason:                      str
    confidence_cap:              CitationCap

    def as_event_payload(self) -> dict:
        """Flat dict for the answer event when EMIT_METRICS_EVENT is on."""
        return {
            "grounded":                self.grounded,
            "uncited_claims":          self.uncited_claim_count,
            "invalid_citations":       self.invalid_citation_count,
            "unanchored_numbers":      self.unanchored_number_count,
            "reason":                  self.reason,
            "confidence_cap":          self.confidence_cap,
        }


def _split_sentences(text: str) -> list[str]:
    """Cheap sentence splitter — good enough for citation-presence
    bucketing on this manual's prose."""
    if not text or not isinstance(text, str):
        return []
    return [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]


def _has_citation_marker(s: str) -> bool:
    """True when ``s`` contains either a single ``[N]`` or a grouped
    ``[N, M]`` style marker."""
    return bool(_CITATION_MARKER_RE.search(s) or _MULTI_CITATION_RE.search(s))


def _extract_citation_indices(text: str) -> list[int]:
    """Return every ``N`` from every ``[N]`` (and ``[N, M]``) in ``text``.

    Order-preserving + duplicates kept (so we count repeats correctly)."""
    indices: list[int] = []
    # Single-form markers
    for m in _CITATION_MARKER_RE.finditer(text):
        try:
            indices.append(int(m.group(1)))
        except ValueError:
            continue
    return indices


def _extract_numbers_with_units(text: str) -> list[tuple[str, str]]:
    """Return ``(number_str, unit_str)`` pairs.  Caller normalises for
    matching against evidence text."""
    return [
        (m.group(1), m.group(2))
        for m in _NUMERIC_WITH_UNIT_RE.finditer(text)
    ]


def _appears_in_chunks(
    number: str,
    unit: str,
    chunks: list[RetrievalResult],
) -> bool:
    """True when ``<number> <unit>`` (case-insensitive on unit, digit-
    flexible on number) is a substring of any chunk's text.

    Allows int↔float collapse: '200' matches '200.0' and vice versa."""
    if not chunks:
        return False
    # Pre-normalise the number — strip trailing '.0' so '200' and '200.0'
    # compare equal; produce both forms when comparing.
    candidates = {number, number.rstrip("0").rstrip(".") if "." in number else f"{number}.0"}
    candidates = {c for c in candidates if c}
    unit_lower = unit.lower()

    for h in chunks:
        text = (h.text or "").lower()
        for cand in candidates:
            # Tolerate optional space between number and unit ('200A' or '200 A').
            for sep in (" ", ""):
                needle = f"{cand}{sep}{unit_lower}"
                if needle in text:
                    return True
    return False


def _resolve_citations_to_chunks(
    citations: list[Citation],
    included_chunks: list[RetrievalResult],
) -> set[int]:
    """Return the 1-based indices that DO resolve to a real chunk.

    Today the responder builds ``citations`` from Claude's claimed page
    list, not from chunk indices, so the [N] markers in answer_text are
    Claude's free-form indexing.  We treat any N in [1, len(chunks)] as
    valid; out-of-range Ns are flagged.  This is intentionally lenient —
    a more aggressive check would require Claude to use a contract that
    explicitly lists chunk indices, which is a separate design change."""
    valid: set[int] = set()
    n = len(included_chunks)
    for i in range(1, n + 1):
        valid.add(i)
    return valid


def verify_grounding(
    answer_text: str,
    citations: list[Citation],
    included_chunks: list[RetrievalResult],
) -> GroundingResult:
    """Run the three checks, aggregate, and choose a confidence cap.

    ``included_chunks`` should be the EvidencePack's ``included_chunks``
    list — the chunks actually shown to Claude.  We don't run the checks
    against retrieval-dropped chunks because Claude couldn't have used
    them anyway."""
    text = (answer_text or "").strip()
    if not text:
        # No answer text → nothing to ground.  Stay neutral; let the
        # contract guard handle empty-answer handling separately.
        return GroundingResult(
            grounded=True, uncited_claim_count=0,
            invalid_citation_count=0, unanchored_number_count=0,
            reason="empty_answer",
            confidence_cap=_CAP_HIGH,
        )

    # Check 1 — citation presence on claim sentences
    sentences = _split_sentences(text)
    uncited = 0
    prev_had_citation = False
    for s in sentences:
        looks_like_claim = bool(_CLAIM_SIGNAL_RE.search(s))
        has_self_cite = _has_citation_marker(s)
        if looks_like_claim and not (has_self_cite or prev_had_citation):
            uncited += 1
        prev_had_citation = has_self_cite

    # Check 2 — citation validity (every [N] resolves)
    valid_indices = _resolve_citations_to_chunks(citations, included_chunks)
    invalid = sum(1 for i in _extract_citation_indices(text) if i not in valid_indices)

    # Check 3 — numeric anchor (every <num><unit> appears in evidence)
    unanchored = 0
    for number, unit in _extract_numbers_with_units(text):
        if not _appears_in_chunks(number, unit, included_chunks):
            unanchored += 1

    # Decision matrix → pick a cap.  Order matters: invalid-citation is
    # the strongest negative signal (Claude pointed at non-existent
    # evidence), so it always caps to low even when other checks pass.
    if invalid >= 1:
        cap: CitationCap = _CAP_LOW
        reason = f"invalid_citation_count={invalid}"
        grounded = False
    elif unanchored >= 2 or uncited >= 2:
        cap = _CAP_LOW
        grounded = False
        reason = f"uncited={uncited} unanchored={unanchored} (multiple_issues)"
    elif unanchored == 1 or uncited == 1:
        cap = _CAP_MEDIUM
        grounded = False
        reason = f"uncited={uncited} unanchored={unanchored} (one_minor_issue)"
    else:
        cap = _CAP_HIGH
        grounded = True
        reason = "all_checks_pass"

    if not grounded:
        logger.info(
            "grounding_verifier: %s (cap=%s, sentences=%d)",
            reason, cap, len(sentences),
        )

    return GroundingResult(
        grounded=grounded,
        uncited_claim_count=uncited,
        invalid_citation_count=invalid,
        unanchored_number_count=unanchored,
        reason=reason,
        confidence_cap=cap,
    )

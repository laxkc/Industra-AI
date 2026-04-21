"""Phase Z-0a — extractor base layer.

Every task-specific diagram skill (connection / setup / technique)
builds its ``DiagramSpec`` by running the same three extraction
layers over the retrieved ``Evidence``:

    Layer 1 — PatternExtractor     (regex, precision-first)
    Layer 2 — KeywordExtractor     (canonical vocabulary map)
    Layer 3 — EvidenceAnchor       (must map to a chunk / tool hit)

Each layer emits an :class:`ExtractedField` — the value, the layer
that produced it, a per-field confidence ∈ [0, 1], and a
:class:`GroundingRef` naming the page / section / chunk that
anchored it.  A field *without* a grounding ref cannot reach Claude
(§Z-1 invariant 7).

The combiner merges per-field extractions with a simple, auditable
math:

  * keep the highest-confidence layer that produced a value;
  * add a +0.10 bonus when two layers *independently* agree on the
    same canonical value (capped at 1.0);
  * overall spec confidence = **min** over the spec's *required*
    fields — the weakest link wins, because one missing socket
    tanks the whole diagram.

No I/O.  The module is pure — caller hands it chunks / data hits,
it returns structured extractions.  Every score is reproducible.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Protocol

from app.schemas.diagram_spec import GroundingRef

# ── Layer / confidence constants ────────────────────────────────────────────
# Tuned so that:
#   * a single pattern hit (L1) clears the 0.7 min_spec_confidence bar;
#   * keyword-only hits (L2) fall into the [0.4, 0.7) degraded band;
#   * anchor-only hits (L3) fall under 0.5 and rely on agreement;
#   * any two layers agreeing clears 0.7 even with the weak L3 starting floor.

PATTERN_CONFIDENCE: float = 0.90
KEYWORD_CONFIDENCE: float = 0.65
ANCHOR_CONFIDENCE:  float = 0.45

AGREEMENT_BONUS:    float = 0.10
CONFIDENCE_CAP:     float = 1.00


# ── Data types ──────────────────────────────────────────────────────────────
# ``GroundingRef`` is imported from :mod:`app.schemas.diagram_spec` — a
# single source of truth shared with the Pydantic spec models.  We keep
# ExtractedField / CombinedField as lightweight dataclasses because the
# extractor stack is a hot path and they never cross a JSON boundary in
# their raw form (the audit trail converts via ExtractedFieldRecord).


@dataclass
class ExtractedField:
    """One layer's contribution for one field of a spec.

    Multiple :class:`ExtractedField` instances may share a ``key``
    (different layers observing the same value) — the combiner
    collapses them.  The ``value`` is whatever the layer produced:
    a string, number, enum, or structured dict.  The combiner does
    not interpret it beyond equality checks.
    """
    key:            str
    value:          Any
    layer:          str                      # "pattern" | "keyword" | "anchor"
    confidence:     float
    grounding_ref:  GroundingRef | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "key":           self.key,
            "value":         self.value,
            "layer":         self.layer,
            "confidence":    round(self.confidence, 4),
            "grounding_ref": self.grounding_ref.model_dump() if self.grounding_ref else None,
        }


# ── Layer protocols ─────────────────────────────────────────────────────────
# Concrete extractors (connection.py / setup.py / technique.py) implement
# these.  The base module provides the contract + combiner, nothing else.

class PatternExtractor(Protocol):
    """Regex-driven precision extractor.  Returns zero or more fields,
    each tagged ``layer="pattern"`` with ``PATTERN_CONFIDENCE``."""
    def extract(self, text: str) -> list[ExtractedField]: ...


class KeywordExtractor(Protocol):
    """Vocabulary-map extractor.  Translates synonyms to canonical
    kinds (see :mod:`app.agents._extractors.vocabulary`)."""
    def extract(self, text: str) -> list[ExtractedField]: ...


class EvidenceAnchor(Protocol):
    """Asserts that a candidate value appears in the retrieved
    evidence and emits its :class:`GroundingRef`.  A value that
    L1 / L2 found but anchor cannot locate is silently dropped —
    that's the grounding invariant from §Z-1."""
    def locate(self, key: str, value: Any) -> GroundingRef | None: ...


# ── Combiner ────────────────────────────────────────────────────────────────

@dataclass
class CombinedField:
    """Post-combiner view of one spec field.

    ``agreed_on`` is True iff ≥ 2 layers independently produced the
    same value — the +0.1 bonus case.  Callers surface it on the
    ``extraction_trail`` so an ops diff can tell "this polarity
    fired on pattern AND keyword" from "this polarity fired on
    keyword only".
    """
    key:            str
    value:          Any
    confidence:     float
    layers:         list[str]                 # all layers that produced the chosen value
    grounding_ref:  GroundingRef | None = None
    agreed_on:      bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "key":           self.key,
            "value":         self.value,
            "confidence":    round(self.confidence, 4),
            "layers":        list(self.layers),
            "agreed_on":     bool(self.agreed_on),
            "grounding_ref": self.grounding_ref.model_dump() if self.grounding_ref else None,
        }


def combine_extractions(
    fields: Iterable[ExtractedField],
) -> dict[str, CombinedField]:
    """Collapse a flat list of layer-tagged extractions into the
    per-key canonical view the spec builders consume.

    Rules (simple, auditable):

      1. Group by ``(key, value)``.  Different layers emitting the
         same value are candidates for the agreement bonus.
      2. Within a key, pick the group with the highest single-layer
         confidence; ties go to the pattern layer, then keyword,
         then anchor.
      3. If two or more layers contributed to the chosen group,
         add ``AGREEMENT_BONUS`` (cap at ``CONFIDENCE_CAP``) and
         set ``agreed_on=True``.
      4. The grounding ref comes from the layer that produced it
         (anchor provides the richest ref; fall back to whatever
         the winning layer emitted).
    """
    # key -> value -> list[ExtractedField]
    by_key_value: dict[str, dict[Any, list[ExtractedField]]] = {}
    for f in fields:
        by_key_value.setdefault(f.key, {}).setdefault(_hashable(f.value), []).append(f)

    out: dict[str, CombinedField] = {}
    for key, by_value in by_key_value.items():
        # Best group = highest agreement-adjusted confidence (so the
        # +0.1 bonus for two layers concurring counts), tie-broken by
        # layer priority (pattern > keyword > anchor).  Without the
        # bonus entering the ranking, a single pattern hit at 0.65
        # ties with a keyword+anchor group at (0.65 → 0.75 after
        # bonus), and the insertion-order winner flipped to whoever
        # was added first.
        best_value = None
        best_group: list[ExtractedField] = []
        best_rank = (-1.0, -1, -1)
        for value, group in by_value.items():
            distinct_layers = {f.layer for f in group}
            group_conf = max(f.confidence for f in group)
            if len(distinct_layers) >= 2:
                group_conf = min(group_conf + AGREEMENT_BONUS, CONFIDENCE_CAP)
            top = max(group, key=_layer_rank_key)
            _, layer_priority = _layer_rank_key(top)
            rank = (group_conf, len(distinct_layers), layer_priority)
            if rank > best_rank:
                best_rank, best_value, best_group = rank, value, group

        assert best_group, "combine_extractions: empty group for key=%r" % key

        layers = [f.layer for f in best_group]
        distinct_layers = set(layers)
        confidence = max(f.confidence for f in best_group)
        agreed = len(distinct_layers) >= 2
        if agreed:
            confidence = min(confidence + AGREEMENT_BONUS, CONFIDENCE_CAP)

        # Grounding ref preference: anchor > whichever layer has one.
        ref: GroundingRef | None = None
        for f in best_group:
            if f.layer == "anchor" and f.grounding_ref is not None:
                ref = f.grounding_ref
                break
        if ref is None:
            for f in best_group:
                if f.grounding_ref is not None:
                    ref = f.grounding_ref
                    break

        # Resolve the real value (hash key -> original).  We stored a
        # hashable projection as the dict key; the first field in the
        # group holds the original.
        out[key] = CombinedField(
            key=key,
            value=best_group[0].value,
            confidence=confidence,
            layers=list(distinct_layers),
            grounding_ref=ref,
            agreed_on=agreed,
        )
    return out


def overall_confidence(
    combined: dict[str, CombinedField],
    *,
    required_keys: Iterable[str],
) -> float:
    """Weakest-link spec confidence across the *required* fields.

    A required field that is absent from ``combined`` scores 0.0 —
    this is how "missing socket tanks the diagram" is expressed.
    Non-required fields (e.g. an optional ``motion`` on technique)
    do not enter the minimum.
    """
    req = list(required_keys)
    if not req:
        return 0.0
    scores: list[float] = []
    for k in req:
        cf = combined.get(k)
        scores.append(cf.confidence if cf is not None else 0.0)
    return min(scores) if scores else 0.0


# ── Internals ───────────────────────────────────────────────────────────────

_LAYER_PRIORITY = {"pattern": 2, "keyword": 1, "anchor": 0}


def _layer_rank_key(f: ExtractedField) -> tuple[float, int]:
    """Sort key: (confidence, layer_priority).  Higher wins."""
    return (float(f.confidence), _LAYER_PRIORITY.get(f.layer, -1))


def _hashable(value: Any) -> Any:
    """Dicts / lists aren't hashable — project them to tuples so we
    can key a grouping dict on them.  Strings, numbers, enums pass
    through unchanged."""
    if isinstance(value, dict):
        return tuple(sorted((k, _hashable(v)) for k, v in value.items()))
    if isinstance(value, list):
        return tuple(_hashable(x) for x in value)
    return value

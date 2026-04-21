"""Phase Z-0b — canonical vocabulary map.

One synonym → canonical-kind table, organised by **category** so the
kind-specific extractors (connection / setup / technique) can ask
for only what they care about:

    canonicalize("connect the ground clamp to the workpiece",
                 categories=["component", "polarity"])

The vocabulary is the Layer 2 ("keyword") source in the extractor
stack — it translates user / manual phrasing to a canonical token
the spec builders can key on without caring about casing, hyphens,
or industry paraphrasing.

Design notes
------------
* Case-insensitive.  Word-boundary matched.  Multi-word synonyms
  are allowed (e.g. ``"ground clamp"``, ``"reverse polarity"``).
* Synonyms inside a category are UNIQUE — a given phrase cannot
  map to two canonical kinds.  The tests pin this.
* Every canonical kind is reachable from at least two synonyms
  (pinned by ``test_every_canonical_has_multiple_synonyms``).  If
  that bar breaks, the vocabulary is too brittle to be the keyword
  layer of the stack.
* No I/O.  The module compiles regexes once at import and serves
  them from module-level constants.

What's in here (~140 entries total):

    component       physical parts (machine, torch, workpiece, …)
    polarity        DCEP / DCEN / AC
    direction       push / drag / uphill / downhill
    motion          weave / stringer / oscillate
    socket_role     electrode / ground terminals on the machine
    process         MIG / TIG / Stick / Flux-core
    material        mild_steel / stainless / aluminum

This covers every spec field the three task-specific extractors
need.  Adding a new category is an ~8-line change; adding a
synonym is one line.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable


# ── Public types ────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class VocabHit:
    """One successful match.  ``start``/``end`` are char offsets into
    the input text so the anchor layer can correlate the match to a
    chunk's text span when needed."""
    category:  str
    canonical: str
    synonym:   str
    start:     int
    end:       int


# ── Vocabulary tables ───────────────────────────────────────────────────────
# Order within a category doesn't affect correctness but we keep
# longer / more specific synonyms first — the compiled regex uses
# alternation, which Python evaluates left-to-right.  Longer-first
# avoids "mig gun" matching as "gun" before the combined phrase.

VOCABULARY: dict[str, dict[str, list[str]]] = {
    "component": {
        "machine":       ["welding machine", "power source", "power supply",
                          "machine", "welder", "unit"],
        "torch":         ["mig gun", "tig torch", "welding gun",
                          "welding torch", "torch", "gun"],
        "workpiece":     ["base metal", "parent metal", "work piece",
                          "workpiece", "work"],
        "ground_clamp":  ["ground clamp", "earth clamp", "earth clip",
                          "return lead", "work clamp", "ground lead"],
        "electrode":     ["stick electrode", "tig electrode",
                          "tungsten electrode", "electrode", "tungsten"],
        "filler_rod":    ["filler rod", "filler wire", "filler metal",
                          "welding rod", "tig rod"],
        "gas_line":      ["shielding gas line", "gas line", "gas hose",
                          "gas supply", "gas inlet"],
        "gas_bottle":    ["argon bottle", "gas cylinder", "gas bottle",
                          "gas tank", "cylinder", "tank"],
        "regulator":     ["gas regulator", "flow regulator",
                          "regulator", "flowmeter"],
        "cable":         ["welding cable", "power cable",
                          "cable", "lead"],
        "wire_feeder":   ["wire feeder", "wire drive", "feeder"],
    },

    "polarity": {
        "DCEP": ["electrode positive", "reverse polarity", "dc reverse",
                 "dcep", "dcrp", "dc+", "dc plus"],
        "DCEN": ["electrode negative", "straight polarity", "dc straight",
                 "dcen", "dcsp", "dc-", "dc minus"],
        "AC":   ["alternating current", "ac current", "ac"],
    },

    "direction": {
        "push":     ["forehand technique", "forehand", "forward angle",
                     "push", "leading"],
        "drag":     ["backhand technique", "backhand",
                     "drag", "pull", "trailing", "lagging"],
        "uphill":   ["vertical up", "uphill", "going up", "upward"],
        "downhill": ["vertical down", "downhill", "going down", "downward"],
    },

    "motion": {
        "weave":     ["side to side", "zigzag",
                      "weaving", "weave", "oscillation"],
        "stringer":  ["stringer bead", "straight bead",
                      "stringer", "no weave"],
        "oscillate": ["circular motion", "crescent motion",
                      "oscillate", "crescent"],
    },

    "socket_role": {
        "electrode_socket": ["electrode socket", "electrode terminal",
                             "torch socket", "positive terminal"],
        "ground_socket":    ["ground socket", "work socket",
                             "ground terminal", "work terminal",
                             "return socket"],
    },

    "process": {
        "MIG":        ["mig welding", "gmaw", "wire-feed", "wire feed", "mig"],
        "TIG":        ["tig welding", "gtaw", "tungsten inert gas", "tig"],
        "Stick":      ["stick welding", "smaw", "shielded metal arc",
                       "stick", "mma"],
        "Flux-core":  ["flux-core", "flux core", "fcaw", "flux-cored"],
    },

    "material": {
        "mild_steel": ["mild steel", "carbon steel", "low-carbon steel",
                       "ordinary steel"],
        "stainless":  ["stainless steel", "stainless", "ss"],
        "aluminum":   ["aluminum", "aluminium", "al"],
        "cast_iron":  ["cast iron", "ci"],
    },
}


# ── Compiled regex per category (case-insensitive, word-bounded) ────────────
# Sort synonyms longest-first so alternation prefers the specific
# multi-word phrase over a sub-word match ("mig gun" over "gun").

def _compile_category(synonyms: dict[str, list[str]]) -> re.Pattern[str]:
    all_synonyms: list[tuple[str, str]] = []
    for canonical, variants in synonyms.items():
        for v in variants:
            all_synonyms.append((canonical, v))
    # Longest synonym first so alternation is greedy-ish.
    all_synonyms.sort(key=lambda cv: -len(cv[1]))
    alternation = "|".join(re.escape(v) for _, v in all_synonyms)
    return re.compile(rf"(?<!\w)(?:{alternation})(?!\w)", re.IGNORECASE)


_PATTERNS: dict[str, re.Pattern[str]] = {
    cat: _compile_category(table) for cat, table in VOCABULARY.items()
}

# Reverse lookup: (category, lowercased_synonym) -> canonical.
_REVERSE: dict[tuple[str, str], str] = {}
for _cat, _table in VOCABULARY.items():
    for _canonical, _variants in _table.items():
        for _v in _variants:
            key = (_cat, _v.lower())
            assert key not in _REVERSE, (
                f"duplicate synonym {_v!r} in category {_cat!r}: "
                f"maps to both {_REVERSE[key]!r} and {_canonical!r}"
            )
            _REVERSE[key] = _canonical


# ── Public API ──────────────────────────────────────────────────────────────

def categories() -> list[str]:
    """Every category name, stable order."""
    return list(VOCABULARY.keys())


def canonical_values(category: str) -> list[str]:
    """Every canonical value in a category.  Raises KeyError on
    unknown category — unknown categories are a bug, not a run-time
    condition."""
    return list(VOCABULARY[category].keys())


def lookup(synonym: str, *, category: str) -> str | None:
    """Look up a single synonym.  Case-insensitive, whitespace
    normalised.  Returns the canonical kind or ``None``."""
    return _REVERSE.get((category, " ".join(synonym.lower().split())))


def canonicalize(
    text: str,
    *,
    categories: Iterable[str] | None = None,
) -> list[VocabHit]:
    """Scan ``text`` for every vocabulary hit in the requested
    ``categories`` (or all when omitted).  Hits are returned in the
    order they appear — callers that want the first hit of each kind
    should deduplicate.

    Overlapping hits within the same category are resolved by the
    compiled regex's greediness (longer alternatives sort first).
    Overlaps *across* categories are permitted: "push" on a torch
    can be both a direction and, theoretically, an action; callers
    pass ``categories`` to narrow scope.
    """
    cats = list(categories) if categories is not None else list(VOCABULARY.keys())
    out: list[VocabHit] = []
    for cat in cats:
        pattern = _PATTERNS.get(cat)
        if pattern is None:
            raise KeyError(f"unknown vocabulary category: {cat!r}")
        for m in pattern.finditer(text):
            synonym = m.group(0)
            canonical = _REVERSE[(cat, " ".join(synonym.lower().split()))]
            out.append(VocabHit(
                category=cat,
                canonical=canonical,
                synonym=synonym,
                start=m.start(),
                end=m.end(),
            ))
    # Sort by start offset so callers see the text-order sequence.
    out.sort(key=lambda h: (h.start, h.end))
    return out


__all__ = [
    "VOCABULARY",
    "VocabHit",
    "canonical_values",
    "canonicalize",
    "categories",
    "lookup",
]

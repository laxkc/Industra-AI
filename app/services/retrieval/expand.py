"""
Query expansion for hybrid retrieval.

Reads a curated welding-domain synonym table from ``data/synonyms.json`` and
produces a small, bounded set of alternative phrasings for a user query.
The Retrieval Agent fans out across these expansions, unions the results, and
deduplicates by ``chunk_id`` before RRF merge.

Design rules
------------
* Pure, synchronous, no I/O per call — the synonym table loads once at import.
* Expansions are a *superset* of the original query (the original is always
  returned first, so retrieval never loses the user's exact phrasing).
* Bounded fan-out: at most ``MAX_EXPANSIONS`` total queries (default 4 — one
  original plus three expansions).
* Deterministic ordering — same input → same output.

Public API
----------
    expand_query(query: str, max_expansions: int = 4) -> list[str]
    load_synonyms() -> dict  # primarily for tests
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

# ── Paths ─────────────────────────────────────────────────────────────────────

_DATA_ROOT = Path(__file__).resolve().parents[3] / "data"
_SYNONYMS_PATH = _DATA_ROOT / "synonyms.json"

# ── Public constants ──────────────────────────────────────────────────────────

MAX_EXPANSIONS = 4
MIN_TOKEN_LEN = 2  # ignore 1-2 char tokens when matching phrases

# Categories inside synonyms.json that carry alias tables.
# (meta and _house_rules are skipped automatically.)
_MATCH_CATEGORIES = (
    "processes",
    "equipment",
    "symptoms",
    "parameters",
    "materials",
    "gas_mixes",
    "safety",
    "abbreviations",
)


# ── Loader ────────────────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def load_synonyms() -> dict:
    """Load and cache the raw synonyms table. Returns {} if the file is missing."""
    if not _SYNONYMS_PATH.exists():
        return {}
    with _SYNONYMS_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


@lru_cache(maxsize=1)
def _flat_lookup() -> dict[str, list[str]]:
    """
    Flatten every ``{key: aliases[]}`` pair across all match categories into a
    single normalised lookup dict.  Keys are lower-cased and whitespace-collapsed.

    Bi-directional: if ``mig → [gmaw, ...]``, we also add ``gmaw → [mig, ...]``.
    """
    raw = load_synonyms()
    flat: dict[str, set[str]] = {}

    def _add(key: str, aliases: list[str]) -> None:
        k = _normalise(key)
        flat.setdefault(k, set()).update(_normalise(a) for a in aliases if a)
        # bi-directional
        for a in aliases:
            na = _normalise(a)
            flat.setdefault(na, set()).add(k)

    for cat in _MATCH_CATEGORIES:
        section = raw.get(cat) or {}
        if not isinstance(section, dict):
            continue
        for key, aliases in section.items():
            if not isinstance(aliases, list):
                continue
            _add(key, aliases)

    # Return lists so callers can't mutate the cached sets
    return {k: sorted(v - {k}) for k, v in flat.items()}


# ── Normalisation ─────────────────────────────────────────────────────────────

_WS_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^\w\s'-]")  # keep apostrophes/hyphens for terms like "bird's nest", "flux-cored"


def _normalise(text: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace."""
    if not text:
        return ""
    t = text.lower()
    t = _PUNCT_RE.sub(" ", t)
    t = _WS_RE.sub(" ", t).strip()
    return t


# ── Core expansion ────────────────────────────────────────────────────────────

def _find_matches(normalised_query: str) -> list[tuple[str, tuple[str, ...]]]:
    """
    Return list of (matched_key, aliases) tuples for every synonym key whose
    normalised form appears as a whole phrase inside the query.

    Longest keys are tried first so that "wire feed speed" beats "wire" when
    both are present in the lookup.
    """
    lookup = _flat_lookup()
    if not lookup or not normalised_query:
        return []

    # Sort keys by length desc → prefer longer phrase matches first
    sorted_keys = sorted(lookup.keys(), key=lambda k: len(k), reverse=True)

    query_padded = f" {normalised_query} "
    matches: list[tuple[str, tuple[str, ...]]] = []
    consumed_spans: list[tuple[int, int]] = []

    for key in sorted_keys:
        if len(key) < MIN_TOKEN_LEN:
            continue
        key_padded = f" {key} "
        start = query_padded.find(key_padded)
        if start == -1:
            continue
        end = start + len(key_padded)
        # Skip if this span overlaps with one we've already consumed by a longer key
        if any(not (end <= s or start >= e) for s, e in consumed_spans):
            continue
        consumed_spans.append((start, end))
        aliases = tuple(lookup[key])
        if aliases:
            matches.append((key, aliases))

    return matches


def _substitute_once(normalised_query: str, key: str, alias: str) -> str:
    """Replace the first whole-phrase occurrence of ``key`` with ``alias``."""
    padded_query = f" {normalised_query} "
    replaced = padded_query.replace(f" {key} ", f" {alias} ", 1)
    return replaced.strip()


def expand_query(query: str, max_expansions: int = MAX_EXPANSIONS) -> list[str]:
    """
    Return a bounded list of query variants.

    The first element is always the original (trimmed) query.  Subsequent
    elements are generated by substituting one matched welding-domain phrase
    with one of its aliases, preferring matches that come from longer source
    phrases and from rarer alias lists.

    Example
    -------
    >>> expand_query("wire not feeding in my mig gun")[:3]
    ['wire not feeding in my mig gun',
     'wire stops feeding in my mig gun',
     'wire not feeding in my gmaw gun']

    Parameters
    ----------
    query : str
        The user's raw question.
    max_expansions : int
        Hard cap on the returned list length.  Always ≥ 1 (the original).
    """
    original = query.strip()
    if not original:
        return []

    cap = max(1, min(int(max_expansions), MAX_EXPANSIONS))
    variants: list[str] = [original]
    if cap == 1:
        return variants

    normalised = _normalise(original)
    matches = _find_matches(normalised)
    if not matches:
        return variants

    # Round-robin across matched keys so every key contributes at least one
    # expansion before any key's second alias is used.  Without this, a
    # multi-alias key like "duty cycle" would burn the entire cap and starve
    # out a sibling match like "gmaw" (which a caller may specifically depend
    # on for process aliasing).
    #
    # Within a key's aliases, prefer short single-token codes (``mig``,
    # ``dcen``) over multi-word expansions (``gas metal arc welding``) —
    # retrieval indexes these codes directly, so the short form is more
    # useful than a long synonym that drifts from the original phrasing.
    seen: set[str] = {_normalise(original)}

    def _alias_sort_key(alias: str) -> tuple[int, str]:
        return (alias.count(" "), alias)

    alias_queues = [
        (key, sorted(aliases, key=_alias_sort_key))
        for key, aliases in matches
    ]
    while alias_queues and len(variants) < cap:
        still_have_aliases = []
        for key, queue in alias_queues:
            if not queue:
                continue
            alias = queue.pop(0)
            candidate = _substitute_once(normalised, key, alias)
            n = _normalise(candidate)
            if n and n not in seen:
                variants.append(candidate)
                seen.add(n)
                if len(variants) >= cap:
                    break
            if queue:
                still_have_aliases.append((key, queue))
        alias_queues = still_have_aliases

    return variants

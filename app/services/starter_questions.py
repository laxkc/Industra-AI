"""
Starter-question generator — Forge v6 dynamic starters.

Two tiers:

  * **Tier-a (heuristic, S-2)** — read the session's embedded-doc chunks,
    pick up to 4 distinct section headings, template each into one of
    the four intent slots (setup / setup-specs / troubleshoot /
    duty-cycle) so the Ready summary's "Try asking" card always shows a
    mix of answer types.

  * **Tier-b (LLM polish, S-3b)** — pass the 4 heuristic candidates
    through `_llm.call_tool_use` to rewrite them into natural phrasing
    ("How do I power outlet wiring?" → "How do I wire the power
    outlet?"). Cached in-process by a SHA-256 of the candidates so
    repeat requests with the same heuristic output skip the LLM. On
    any LLM failure the tier-a output is returned unchanged.

Opt-in via env flag `STARTER_LLM_POLISH` (default: "1" = on when an
API key is configured; "0" = heuristic-only). Tests stub the LLM
client via `_llm.set_client` so they don't hit the wire.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from dataclasses import dataclass

from app.agents import _llm
from app.database import get_db
from app.schemas.starter import StarterIntent, StarterOutput, StarterQuestion

_log = logging.getLogger(__name__)

# Four fixed slots.  Each starter derived from a section heading takes one
# slot (round-robin), guaranteeing a spread across answer types even when
# the doc only produces a couple of headings we like.
@dataclass(frozen=True)
class _Slot:
    intent: StarterIntent
    output_type: StarterOutput
    label: str
    template: str  # `{h}` = heading text


_SLOTS: tuple[_Slot, ...] = (
    _Slot(
        intent="setup",
        output_type="text",
        label="HOW-TO",
        template="How do I {h}?",
    ),
    _Slot(
        intent="setup",
        output_type="card",
        label="SETTINGS",
        template="What are the recommended settings for {h}?",
    ),
    _Slot(
        intent="troubleshooting",
        output_type="flowchart",
        label="TROUBLESHOOT",
        template="What do I do if {h} isn't working?",
    ),
    _Slot(
        intent="duty_cycle",
        output_type="calculator",
        label="SPECS",
        template="What are the spec values for {h}?",
    ),
)

# Reject headings that don't make sense as templated questions.
_REJECT_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"^(untitled|table of contents|index|introduction|overview|copyright|legal|trademark)$", re.IGNORECASE),
    re.compile(r"^(appendix|glossary|preface|foreword|acknowledg|about this manual)", re.IGNORECASE),
    re.compile(r"^page \d+$", re.IGNORECASE),
    re.compile(r"^chapter \d+$", re.IGNORECASE),
    re.compile(r"^\d+(\.\d+)*\s*$"),  # pure numeric headings like "2.1"
)


def _accept_heading(h: str) -> bool:
    h = h.strip()
    if not h or len(h) < 3 or len(h) > 80:
        return False
    return not any(p.match(h) for p in _REJECT_PATTERNS)


def _normalise_for_template(heading: str) -> str:
    """Strip leading numbering + lowercase first letter so the heading reads
    naturally inside `How do I {h}?` and its siblings.

    Examples:
      '3.2 Replacing the filter'     → 'replacing the filter'
      'Chapter 4 — Settings'         → 'Settings'  (kept capitalized — fine inline)
      'Power outlet wiring'          → 'power outlet wiring'
    """
    h = heading.strip()
    # Drop leading section numbers like "3.2 " or "12 -"
    h = re.sub(r"^[\d]+(\.[\d]+)*[\s\-–—\.:]*", "", h)
    # Drop leading "Chapter N ·" prefixes
    h = re.sub(r"^Chapter\s+\d+[\s\-–—\.:]*", "", h, flags=re.IGNORECASE)
    # Lowercase first letter if the rest isn't all-caps
    if h and h[0].isupper() and not h.isupper():
        h = h[0].lower() + h[1:]
    return h.strip()


def _heading_id(session_id: str, heading: str, slot_index: int) -> str:
    """Stable starter id — deterministic across repeat fetches for the same
    (session, heading, slot) triple so React keys + analytics stay stable."""
    digest = hashlib.sha256(f"{session_id}:{slot_index}:{heading}".encode()).hexdigest()
    return f"starter-{digest[:16]}"


def _top_headings_for_session(session_id: str, limit: int = 12) -> list[str]:
    """Return distinct section headings from chunks belonging to the session's
    embedded docs, ordered by how often they appear (most-chunks-per-heading
    first — a crude proxy for 'biggest sections')."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT c.section_heading AS heading, COUNT(*) AS n
            FROM chunks c
            JOIN document_versions dv ON dv.id = c.document_version_id
            JOIN documents d          ON d.id  = dv.document_id
            WHERE d.session_id = %s
              AND d.status     = 'embedded'
              AND c.section_heading IS NOT NULL
              AND c.section_heading <> ''
            GROUP BY c.section_heading
            ORDER BY n DESC, c.section_heading ASC
            LIMIT %s
            """,
            (session_id, limit),
        ).fetchall()
    return [r["heading"] for r in rows]


def _generic_fallback(session_id: str) -> list[StarterQuestion]:
    """Used when the session has no usable headings — e.g. a doc without
    section titles, or a minimal plain-text upload. Always 4 items so the
    response still satisfies the `.length(4)` client contract."""
    generic = [
        ("HOW-TO",       "setup",           "text",       "How do I get started with this document?"),
        ("SETTINGS",     "setup",           "card",       "What are the key settings or configurations?"),
        ("TROUBLESHOOT", "troubleshooting", "flowchart",  "What are common issues and how do I fix them?"),
        ("SPECS",        "duty_cycle",      "calculator", "What are the key specifications or limits?"),
    ]
    return [
        StarterQuestion(
            id=_heading_id(session_id, text, i),
            label=label,
            intent=intent,  # type: ignore[arg-type]
            output_type=output,  # type: ignore[arg-type]
            text=text,
        )
        for i, (label, intent, output, text) in enumerate(generic)
    ]


def _heuristic_starter_questions(session_id: str) -> list[StarterQuestion]:
    """Tier-a — template 4 starter prompts from section headings."""
    raw_headings = _top_headings_for_session(session_id, limit=16)
    accepted: list[str] = []
    seen: set[str] = set()
    for h in raw_headings:
        if not _accept_heading(h):
            continue
        key = h.strip().lower()
        if key in seen:
            continue
        seen.add(key)
        accepted.append(h)
        if len(accepted) >= 4:
            break

    if not accepted:
        _log.info(
            "starter_questions.fallback session=%s reason=no_accepted_headings raw_count=%d",
            session_id,
            len(raw_headings),
        )
        return _generic_fallback(session_id)

    # Round-robin pair each heading with a slot so the 4 chips span answer types.
    # If we got fewer than 4 headings, cycle the list to keep 4 total items.
    items: list[StarterQuestion] = []
    for i, slot in enumerate(_SLOTS):
        heading = accepted[i % len(accepted)]
        templated = slot.template.format(h=_normalise_for_template(heading))
        items.append(
            StarterQuestion(
                id=_heading_id(session_id, heading, i),
                label=slot.label,
                intent=slot.intent,
                output_type=slot.output_type,
                text=templated,
            )
        )
    return items


# ── Tier-b: LLM polish ─────────────────────────────────────────────────────────

_POLISH_TOOL: dict = {
    "name": "polished_starters",
    "description": (
        "Rewrite four starter questions into clear, natural phrasing. "
        "Preserve each question's intent, rough topic, and question-form. "
        "Do not invent new topics. Keep each question under 140 characters."
    ),
    "input_schema": {
        "type": "object",
        "required": ["items"],
        "additionalProperties": False,
        "properties": {
            "items": {
                "type": "array",
                "minItems": 4,
                "maxItems": 4,
                "items": {
                    "type": "object",
                    "required": ["text"],
                    "additionalProperties": False,
                    "properties": {
                        "text": {
                            "type": "string",
                            "minLength": 4,
                            "maxLength": 200,
                        },
                    },
                },
            },
        },
    },
}

_POLISH_SYSTEM = (
    "You polish templated starter questions so they read naturally. "
    "You return exactly four polished questions in the same order as the "
    "input, preserving each input's topic and intent. You do not add new "
    "information, rephrase into instructions, or change the question form."
)


def _candidates_hash(items: list[StarterQuestion]) -> str:
    """Stable digest across the 4 candidate texts — drives the polish cache."""
    payload = "\n".join(f"{it.label}|{it.text}" for it in items)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


# Process-local cache.  Bounded to 256 entries — a session fills 1 slot; LRU
# eviction isn't worth the complexity at this scale.
_polish_cache: dict[str, list[str]] = {}
_polish_cache_lock = threading.Lock()
_POLISH_CACHE_MAX = 256


def _polish_cache_get(key: str) -> list[str] | None:
    with _polish_cache_lock:
        return _polish_cache.get(key)


def _polish_cache_put(key: str, polished: list[str]) -> None:
    with _polish_cache_lock:
        if len(_polish_cache) >= _POLISH_CACHE_MAX:
            # Drop an arbitrary entry — starter prompts stay usable from
            # the heuristic output either way, so exact LRU doesn't matter.
            _polish_cache.pop(next(iter(_polish_cache)))
        _polish_cache[key] = polished


def _polish_enabled() -> bool:
    flag = os.environ.get("STARTER_LLM_POLISH", "1").strip().lower()
    if flag in {"0", "false", "no", "off"}:
        return False
    # Only worth calling if a key is configured — avoids hammering a missing
    # backend in local / CI environments.
    from app.config import ANTHROPIC_API_KEY  # noqa: PLC0415

    return bool(ANTHROPIC_API_KEY)


def _polish_with_llm(items: list[StarterQuestion]) -> list[StarterQuestion]:
    """Rewrite candidate texts via the LLM. On any failure returns `items`
    unchanged — tier-a output is always a safe fallback."""
    cache_key = _candidates_hash(items)
    cached = _polish_cache_get(cache_key)
    if cached and len(cached) == len(items):
        return [
            it.model_copy(update={"text": cached[i]}) for i, it in enumerate(items)
        ]

    user_body = json.dumps(
        {"items": [{"label": it.label, "text": it.text} for it in items]},
        ensure_ascii=False,
    )

    try:
        result = _llm.call_tool_use(
            system=_POLISH_SYSTEM,
            user=user_body,
            tool=_POLISH_TOOL,
            max_tokens=512,
            temperature=0.2,
        )
    except Exception as exc:  # pragma: no cover — defensive
        _log.warning("starter_questions.polish raised=%s", exc)
        return items

    if not isinstance(result, dict) or not isinstance(result.get("items"), list):
        return items
    raw = result["items"]
    if len(raw) != len(items):
        return items

    polished_texts: list[str] = []
    for entry in raw:
        if not isinstance(entry, dict):
            return items
        t = entry.get("text")
        if not isinstance(t, str) or not (4 <= len(t) <= 200):
            return items
        polished_texts.append(t.strip())

    _polish_cache_put(cache_key, polished_texts)
    return [
        it.model_copy(update={"text": polished_texts[i]}) for i, it in enumerate(items)
    ]


# ── Public entry point ────────────────────────────────────────────────────────

def generate_starter_questions(session_id: str) -> list[StarterQuestion]:
    """Four starter prompts tailored to the session's embedded docs.

    Returns exactly 4 items. Heuristic templates first; optional LLM
    polish pass rewrites each question into natural phrasing when
    enabled (STARTER_LLM_POLISH=1 + ANTHROPIC_API_KEY set).

    Falls back to generic domain-neutral prompts when the session has
    no usable headings.
    """
    items = _heuristic_starter_questions(session_id)
    if not _polish_enabled():
        return items
    try:
        return _polish_with_llm(items)
    except Exception as exc:  # pragma: no cover — defensive
        _log.warning("starter_questions.polish_wrapper raised=%s", exc)
        return items

"""
Safety-notice lookup backed by ``data/safety_notices.json``.

Two lookup modes:

* ``by_key`` — exact match on a scenario key (snake_case).  Used by the
  Planner / orchestrator when the intent rule-router resolves to a
  specific scenario.
* ``by_keyword`` — fuzzy match across scenario + text_verbatim.  Used by
  the answerer pre-step when it has only free-form user text.

Both modes return one or more full notice objects with verbatim text and
exact provenance.  Because safety answers MUST be quoted verbatim
(refactor plan §7.4 / §8.1), the tool never paraphrases.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.tools._base import HIT, INPUT_OUT_OF_RANGE, MISS, Provenance, ToolError, ToolResult
from app.tools._data_store import load, normalise_text, version_of

TOOL_NAME = "lookup_safety"
_DATA_FILE = "safety_notices"


VALID_MODES = frozenset({"by_key", "by_keyword"})


@dataclass
class SafetyInputs:
    mode: str                   # "by_key" | "by_keyword"
    key: str | None = None
    keyword: str | None = None
    limit: int = 3


# ── Helpers ──────────────────────────────────────────────────────────────────

def _all_notices(data: dict) -> list[dict]:
    return list(data.get("hazards") or []) + list(data.get("symbol_definitions") or [])


def _to_payload(n: dict) -> dict:
    return {
        "key":            n["key"],
        "scenario":       n["scenario"],
        "severity":       n["severity"],
        "text_verbatim":  n["text_verbatim"],   # never paraphrased
    }


def _prov(n: dict) -> Provenance:
    pages = [int(n["source_page"])]
    for cross in n.get("cross_references") or []:
        pages.append(int(cross["source_page"]))
    return Provenance(
        source_doc=n.get("source_doc", "owner-manual"),
        source_pages=pages,
        source_sections=[n["source_section"]],
        data_file=f"data/{_DATA_FILE}.json",
        data_version=version_of(_DATA_FILE),
    )


# ── Main ────────────────────────────────────────────────────────────────────

def lookup_safety(inputs: SafetyInputs) -> ToolResult:
    if inputs.mode not in VALID_MODES:
        return ToolResult(
            status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
            error=ToolError(
                code="unknown_mode",
                message=f"Unknown mode '{inputs.mode}'. Supported: {sorted(VALID_MODES)}.",
            ),
        )

    data = load(_DATA_FILE)
    notices = _all_notices(data)

    if inputs.mode == "by_key":
        if not inputs.key:
            return ToolResult(
                status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
                error=ToolError(code="missing_key", message="`by_key` mode requires `key`."),
            )
        key = inputs.key.strip().lower()
        for n in notices:
            if n["key"] == key:
                return ToolResult(
                    status=HIT, tool_name=TOOL_NAME,
                    payload=_to_payload(n), provenance=_prov(n),
                )
        return ToolResult(
            status=MISS, tool_name=TOOL_NAME,
            error=ToolError(code="no_match", message=f"No safety notice with key '{key}'."),
        )

    # by_keyword
    if not inputs.keyword:
        return ToolResult(
            status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
            error=ToolError(code="missing_keyword", message="`by_keyword` mode requires `keyword`."),
        )
    q = normalise_text(inputs.keyword)
    q_tokens = set(q.split())
    if not q_tokens:
        return ToolResult(
            status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
            error=ToolError(code="empty_keyword", message="Keyword contained no searchable tokens."),
        )

    scored: list[tuple[int, dict]] = []
    for n in notices:
        hay = normalise_text(f"{n.get('scenario','')} {n.get('text_verbatim','')} {n.get('key','')}")
        hay_tokens = set(hay.split())
        overlap = len(q_tokens & hay_tokens)
        if overlap > 0:
            scored.append((overlap, n))

    if not scored:
        return ToolResult(
            status=MISS, tool_name=TOOL_NAME,
            error=ToolError(code="no_match", message=f"No safety notice matched keyword '{inputs.keyword}'."),
        )

    scored.sort(key=lambda x: (-x[0], x[1]["key"]))
    top = scored[: max(1, min(int(inputs.limit), 10))]

    # Multi-hit payload: list of notices + combined provenance.
    payload = {
        "matches": [_to_payload(n) for _, n in top],
    }
    all_pages: list[int] = []
    all_sections: list[str] = []
    for _, n in top:
        p = _prov(n)
        all_pages.extend(p.source_pages)
        all_sections.extend(p.source_sections)
    provenance = Provenance(
        source_doc="owner-manual",
        source_pages=sorted(set(all_pages)),
        source_sections=list(dict.fromkeys(all_sections)),  # preserves order, dedup
        data_file=f"data/{_DATA_FILE}.json",
        data_version=version_of(_DATA_FILE),
    )
    return ToolResult(status=HIT, tool_name=TOOL_NAME, payload=payload, provenance=provenance)

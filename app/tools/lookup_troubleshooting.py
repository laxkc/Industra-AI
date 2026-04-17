"""
Troubleshooting lookup backed by ``data/troubleshooting_index.json``.

Two modes:

* ``by_key``      — exact lookup on the snake_case symptom key (e.g.
  ``"porosity"``, ``"birds_nest"``).
* ``by_symptom``  — fuzzy match across the symptom text + cause text of
  every indexed problem.  Returns up to ``limit`` best matches.

Each returned row is verbatim from the manual's troubleshooting matrix
(pages 37, 42–44).  The caller MUST cite the source page.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.tools._base import HIT, INPUT_OUT_OF_RANGE, MISS, Provenance, ToolError, ToolResult
from app.tools._data_store import load, normalise_text, version_of

TOOL_NAME = "lookup_troubleshooting"
_DATA_FILE = "troubleshooting_index"

VALID_MODES = frozenset({"by_key", "by_symptom"})
VALID_PROCESS_FILTERS = frozenset({"MIG", "FCAW", "TIG", "Stick", "All"})


@dataclass
class TroubleshootingInputs:
    mode: str                    # "by_key" | "by_symptom"
    key: str | None = None
    symptom: str | None = None
    process_filter: str | None = None
    limit: int = 3


# ── Helpers ──────────────────────────────────────────────────────────────────

def _entries(data: dict) -> dict[str, dict]:
    return dict(data.get("entries") or {})


def _to_payload(e: dict) -> dict:
    return {
        "key":            e["key"],
        "symptom":        e["symptom"],
        "process_scope":  list(e.get("process_scope") or []),
        "rows":           list(e.get("rows") or []),
    }


def _prov(e: dict) -> Provenance:
    pages = [int(e["source_page"])]
    for cross in e.get("cross_references") or []:
        pages.append(int(cross["source_page"]))
    return Provenance(
        source_doc=e.get("source_doc", "owner-manual"),
        source_pages=pages,
        source_sections=[e["source_section"]],
        data_file=f"data/{_DATA_FILE}.json",
        data_version=version_of(_DATA_FILE),
    )


def _matches_process_filter(e: dict, pf: str | None) -> bool:
    if not pf:
        return True
    scope = set(e.get("process_scope") or [])
    if "All" in scope:
        return True
    return pf in scope


# ── Main ────────────────────────────────────────────────────────────────────

def lookup_troubleshooting(inputs: TroubleshootingInputs) -> ToolResult:
    if inputs.mode not in VALID_MODES:
        return ToolResult(
            status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
            error=ToolError(
                code="unknown_mode",
                message=f"Unknown mode '{inputs.mode}'. Supported: {sorted(VALID_MODES)}.",
            ),
        )
    if inputs.process_filter and inputs.process_filter not in VALID_PROCESS_FILTERS:
        return ToolResult(
            status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
            error=ToolError(
                code="unknown_process_filter",
                message=f"Unknown process_filter '{inputs.process_filter}'. Supported: {sorted(VALID_PROCESS_FILTERS)}.",
            ),
        )

    data = load(_DATA_FILE)
    entries = _entries(data)

    # ── by_key ──────────────────────────────────────────────────────────────
    if inputs.mode == "by_key":
        if not inputs.key:
            return ToolResult(
                status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
                error=ToolError(code="missing_key", message="`by_key` mode requires `key`."),
            )
        key = inputs.key.strip().lower()
        e = entries.get(key)
        if not e:
            return ToolResult(
                status=MISS, tool_name=TOOL_NAME,
                error=ToolError(code="no_match", message=f"No troubleshooting entry with key '{key}'.",
                                suggestions=[{"key": k} for k in list(entries)[:5]]),
            )
        if not _matches_process_filter(e, inputs.process_filter):
            return ToolResult(
                status=MISS, tool_name=TOOL_NAME,
                error=ToolError(
                    code="process_mismatch",
                    message=(f"Entry '{key}' is scoped to {e.get('process_scope')} "
                             f"which excludes {inputs.process_filter}."),
                ),
            )
        return ToolResult(status=HIT, tool_name=TOOL_NAME, payload=_to_payload(e), provenance=_prov(e))

    # ── by_symptom ──────────────────────────────────────────────────────────
    if not inputs.symptom:
        return ToolResult(
            status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
            error=ToolError(code="missing_symptom", message="`by_symptom` mode requires `symptom`."),
        )
    q = normalise_text(inputs.symptom)
    q_tokens = set(q.split())
    if not q_tokens:
        return ToolResult(
            status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
            error=ToolError(code="empty_symptom", message="Symptom contained no searchable tokens."),
        )

    scored: list[tuple[float, dict]] = []
    for e in entries.values():
        if not _matches_process_filter(e, inputs.process_filter):
            continue
        hay_parts = [e.get("symptom", ""), e.get("key", "")]
        for row in e.get("rows") or []:
            hay_parts.append(row.get("cause", ""))
            hay_parts.append(row.get("solution", ""))
        hay = normalise_text(" ".join(hay_parts))
        hay_tokens = set(hay.split())
        overlap = len(q_tokens & hay_tokens)
        if overlap == 0:
            continue
        # Prefer symptom-field matches: boost if query tokens appear in the symptom line.
        symptom_tokens = set(normalise_text(e.get("symptom", "")).split())
        symptom_boost = len(q_tokens & symptom_tokens) * 0.5
        scored.append((overlap + symptom_boost, e))

    if not scored:
        return ToolResult(
            status=MISS, tool_name=TOOL_NAME,
            error=ToolError(code="no_match", message=f"No troubleshooting entry matched '{inputs.symptom}'."),
        )

    scored.sort(key=lambda x: (-x[0], x[1]["key"]))
    top = scored[: max(1, min(int(inputs.limit), 10))]

    payload = {"matches": [_to_payload(e) for _, e in top]}
    all_pages: list[int] = []
    all_sections: list[str] = []
    for _, e in top:
        pv = _prov(e)
        all_pages.extend(pv.source_pages)
        all_sections.extend(pv.source_sections)
    provenance = Provenance(
        source_doc="owner-manual",
        source_pages=sorted(set(all_pages)),
        source_sections=list(dict.fromkeys(all_sections)),
        data_file=f"data/{_DATA_FILE}.json",
        data_version=version_of(_DATA_FILE),
    )
    return ToolResult(status=HIT, tool_name=TOOL_NAME, payload=payload, provenance=provenance)

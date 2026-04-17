"""
Polarity lookup backed by ``data/polarity_matrix.json``.

Given (process, consumable_type), return the DCEP/DCEN/AC setting and the
exact cable socket instructions from the owner's manual.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.tools._base import HIT, INPUT_OUT_OF_RANGE, MISS, Provenance, ToolError, ToolResult
from app.tools._data_store import load, version_of

TOOL_NAME = "lookup_polarity"
_DATA_FILE = "polarity_matrix"

VALID_PROCESSES = frozenset({"MIG", "TIG", "Stick", "FCAW"})


@dataclass
class PolarityInputs:
    process: str
    consumable_type: str | None = None


def _normalise_process(raw: str) -> str | None:
    if not raw:
        return None
    r = str(raw).strip().lower()
    if r in ("mig", "gmaw"):   return "MIG"
    if r in ("tig", "gtaw"):   return "TIG"
    if r in ("stick", "smaw"): return "Stick"
    if r in ("fcaw", "flux-cored", "flux core", "gasless"): return "FCAW"
    return None


def _score_consumable_match(entry: dict, want: str) -> int:
    """Return 2 for exact-consumable match, 1 for process-only, 0 for mismatch."""
    if not want:
        return 1
    want_l = want.lower()
    entry_l = (entry.get("consumable_type") or "").lower()
    if want_l in entry_l or entry_l in want_l:
        return 2
    return 1


def lookup_polarity(inputs: PolarityInputs) -> ToolResult:
    process = _normalise_process(inputs.process)
    if process is None:
        return ToolResult(
            status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
            error=ToolError(
                code="unknown_process",
                message=f"Unknown process '{inputs.process}'. Supported: {sorted(VALID_PROCESSES)}.",
            ),
        )

    data = load(_DATA_FILE)
    candidates = [e for e in (data.get("entries") or []) if e["process"] == process]
    if not candidates:
        return ToolResult(
            status=MISS, tool_name=TOOL_NAME,
            error=ToolError(code="no_entry", message=f"No polarity entry for {process}."),
        )

    best = max(candidates, key=lambda e: _score_consumable_match(e, inputs.consumable_type or ""))
    payload = {
        "process":             best["process"],
        "consumable_type":     best["consumable_type"],
        "polarity":            best["polarity"],
        "polarity_long":       best.get("polarity_long"),
        "ground_clamp_socket": best.get("ground_clamp_socket"),
        "electrode_socket":    best.get("electrode_socket"),
        "notes":               best.get("notes"),
    }
    return ToolResult(
        status=HIT, tool_name=TOOL_NAME, payload=payload,
        provenance=Provenance(
            source_doc=best["source_doc"],
            source_pages=[int(best["source_page"])],
            source_sections=[best["source_section"]],
            data_file=f"data/{_DATA_FILE}.json",
            data_version=version_of(_DATA_FILE),
        ),
    )

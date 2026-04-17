"""
Deterministic numeric calculator backed by ``data/duty_cycle_curves.json``.

Supported calculators
---------------------
* ``duty_cycle``   — given machine/process/input_voltage/current, return
  the rated duty-cycle %, welding minutes, and rest minutes.
* ``rest_time``    — same as duty_cycle but optimised for "how long must I
  rest?" queries.  Shares the same lookup.
* ``safe_current_range`` — what amperage envelope is the machine rated
  for, given process + input voltage.

The calculator never extrapolates between rated points.  When the exact
current isn't in the table, the tool returns ``MISS`` with ``suggestions``
listing the two nearest rated points.  The caller (answerer or planner)
decides whether to downgrade confidence or ask a clarifying question.

All values come verbatim from ``duty_cycle_curves.json`` which was seeded
from pages 7 and 19 of the OmniPro 220 owner's manual.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.tools._base import (
    HIT,
    INPUT_OUT_OF_RANGE,
    MISS,
    Provenance,
    ToolError,
    ToolResult,
)
from app.tools._data_store import load, version_of

TOOL_NAME = "run_calculator"
_DATA_FILE = "duty_cycle_curves"


# ── Inputs ───────────────────────────────────────────────────────────────────

VALID_CALCULATORS = frozenset({"duty_cycle", "rest_time", "safe_current_range"})
VALID_PROCESSES = frozenset({"MIG", "TIG", "Stick", "FCAW"})
VALID_INPUT_VOLTAGES = frozenset({"120 VAC", "240 VAC"})


@dataclass
class CalculatorInputs:
    calculator: str                 # one of VALID_CALCULATORS
    machine_model: str = "Vulcan OmniPro 220"
    process: str = "MIG"
    input_voltage: str = "240 VAC"
    current_amps: float | None = None  # required for duty_cycle / rest_time


# ── Helpers ──────────────────────────────────────────────────────────────────

def _normalise_voltage(raw: str) -> str | None:
    """Map '120V', '120 VAC', '120 V/60Hz' etc. into the canonical label."""
    if not raw:
        return None
    r = str(raw).lower().replace("/", " ").strip()
    if "120" in r:
        return "120 VAC"
    if "240" in r:
        return "240 VAC"
    return None


def _normalise_process(raw: str) -> str | None:
    if not raw:
        return None
    r = str(raw).strip().lower()
    if r in ("mig", "gmaw", "wire", "solid"): return "MIG"
    if r in ("tig", "gtaw"):                  return "TIG"
    if r in ("stick", "smaw", "arc"):         return "Stick"
    if r in ("fcaw", "flux-cored", "flux core", "flux-cored arc welding", "gasless"): return "FCAW"
    # Pass-through for exact canonical
    for canonical in VALID_PROCESSES:
        if r == canonical.lower():
            return canonical
    return None


def _provenance(point: dict) -> Provenance:
    return Provenance(
        source_doc=point["source_doc"],
        source_pages=[int(point["source_page"])],
        source_sections=[point["source_section"]],
        data_file=f"data/{_DATA_FILE}.json",
        data_version=version_of(_DATA_FILE),
    )


def _nearest_points(points: list[dict], target_amps: float, n: int = 2) -> list[dict]:
    """Return the n rated points closest to ``target_amps`` (same process + voltage filter already applied)."""
    scored = sorted(points, key=lambda p: abs(float(p["current_amps"]) - target_amps))
    return scored[:n]


# ── Main entry point ────────────────────────────────────────────────────────

def run_calculator(inputs: CalculatorInputs) -> ToolResult:
    """Execute a deterministic calculation and return a ToolResult.

    Never raises on caller errors — returns INPUT_OUT_OF_RANGE with a
    machine-readable code so the orchestrator can retry or clarify.
    """
    if inputs.calculator not in VALID_CALCULATORS:
        return ToolResult(
            status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
            error=ToolError(
                code="unknown_calculator",
                message=f"Unknown calculator '{inputs.calculator}'. Supported: {sorted(VALID_CALCULATORS)}.",
            ),
        )

    process = _normalise_process(inputs.process)
    voltage = _normalise_voltage(inputs.input_voltage)
    if process is None:
        return ToolResult(
            status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
            error=ToolError(
                code="unknown_process",
                message=f"Unknown process '{inputs.process}'. Supported: {sorted(VALID_PROCESSES)}.",
            ),
        )
    if voltage is None:
        return ToolResult(
            status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
            error=ToolError(
                code="unknown_voltage",
                message=f"Input voltage '{inputs.input_voltage}' not recognised. Use '120 VAC' or '240 VAC'.",
            ),
        )

    data = load(_DATA_FILE)
    all_points = data.get("points") or []
    scoped = [
        p for p in all_points
        if p["process"] == process
        and p["input_voltage"] == voltage
        and p["machine_model"] == inputs.machine_model
    ]

    # ── safe_current_range — no amperage needed ─────────────────────────────
    if inputs.calculator == "safe_current_range":
        machines = data.get("machine_info") or {}
        info = machines.get(inputs.machine_model)
        if not info:
            return ToolResult(
                status=MISS, tool_name=TOOL_NAME,
                error=ToolError(
                    code="unknown_machine",
                    message=f"Machine '{inputs.machine_model}' not in the duty-cycle dataset.",
                ),
            )
        key = f"{process}_{voltage.replace(' ', '')}"   # e.g. "MIG_240VAC"
        rng = (info.get("current_ranges_amps") or {}).get(key)
        if not rng:
            return ToolResult(
                status=MISS, tool_name=TOOL_NAME,
                error=ToolError(
                    code="no_range",
                    message=f"No rated current range for {process} on {voltage}.",
                ),
            )
        return ToolResult(
            status=HIT, tool_name=TOOL_NAME,
            payload={
                "machine_model": inputs.machine_model,
                "process": process,
                "input_voltage": voltage,
                "min_amps": int(rng[0]),
                "max_amps": int(rng[1]),
            },
            provenance=Provenance(
                source_doc=info["source_doc"],
                source_pages=[int(info["source_page"])],
                source_sections=[info["source_section"]],
                data_file=f"data/{_DATA_FILE}.json",
                data_version=version_of(_DATA_FILE),
            ),
        )

    # ── duty_cycle / rest_time — need amperage ──────────────────────────────
    if inputs.current_amps is None:
        return ToolResult(
            status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
            error=ToolError(
                code="missing_current",
                message=f"The '{inputs.calculator}' calculator requires `current_amps`.",
            ),
        )

    try:
        amps = float(inputs.current_amps)
    except (TypeError, ValueError):
        return ToolResult(
            status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
            error=ToolError(
                code="bad_current",
                message=f"current_amps must be numeric, got {inputs.current_amps!r}.",
            ),
        )

    # Range check: if outside the rated envelope, refuse.
    machines = data.get("machine_info") or {}
    info = machines.get(inputs.machine_model) or {}
    rng = (info.get("current_ranges_amps") or {}).get(
        f"{process}_{voltage.replace(' ', '')}"
    )
    if rng and not (rng[0] <= amps <= rng[1]):
        return ToolResult(
            status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
            error=ToolError(
                code="current_out_of_range",
                message=(
                    f"{amps:g} A is outside the rated envelope for {process} on {voltage} "
                    f"({rng[0]}–{rng[1]} A)."
                ),
            ),
        )

    # Exact match?
    for p in scoped:
        if abs(float(p["current_amps"]) - amps) < 1e-6:
            payload = {
                "machine_model": p["machine_model"],
                "process": p["process"],
                "input_voltage": p["input_voltage"],
                "current_amps": float(p["current_amps"]),
                "duty_cycle_percent": float(p["duty_cycle_percent"]),
                "window_minutes": float(p["window_minutes"]),
                "welding_minutes": round(
                    float(p["window_minutes"]) * float(p["duty_cycle_percent"]) / 100.0, 3
                ),
                "rest_minutes": float(p["rest_minutes"]),
                "approximate_match": False,
            }
            return ToolResult(
                status=HIT, tool_name=TOOL_NAME,
                payload=payload,
                provenance=_provenance(p),
            )

    # No exact match: MISS with nearest rated points
    if not scoped:
        return ToolResult(
            status=MISS, tool_name=TOOL_NAME,
            error=ToolError(
                code="no_scope_rows",
                message=f"No rated duty-cycle points for {process} on {voltage} of {inputs.machine_model}.",
            ),
        )
    nearest = _nearest_points(scoped, amps, n=2)
    suggestions = [
        {
            "current_amps": float(p["current_amps"]),
            "duty_cycle_percent": float(p["duty_cycle_percent"]),
            "source_page": int(p["source_page"]),
        }
        for p in nearest
    ]
    return ToolResult(
        status=MISS, tool_name=TOOL_NAME,
        error=ToolError(
            code="no_exact_rated_point",
            message=(
                f"{amps:g} A is not a rated point for {process} on {voltage}. "
                f"The manual only publishes discrete rated currents."
            ),
            suggestions=suggestions,
        ),
    )

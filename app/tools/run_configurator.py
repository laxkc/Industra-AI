"""
Settings configurator backed by ``data/welding_settings.json``.

Unlike a typical settings matrix, the OmniPro 220 owner's manual
intentionally does NOT publish per-(material, thickness) voltage / WFS
values — those are chosen automatically by the machine's on-device
"Auto Weld" preset when the operator turns the two knobs (page 20).

So ``run_configurator`` honestly reports what the manual *does* say:

* envelope ranges (amps, WFS, OCV) by process + input voltage,
* shielding-gas flow windows by process,
* feed-tensioner settings by consumable type,
* accepted wire diameters,
* a machine-controlled flag when the caller asks for exact V/A at a
  given thickness, telling the answerer "this value is set on the machine,
  not in the manual."

This is the key anti-hallucination feature: if the manual doesn't publish
a number, the tool refuses to return one.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.tools._base import (
    HIT,
    INPUT_OUT_OF_RANGE,
    MISS,
    Provenance,
    ToolError,
    ToolResult,
)
from app.tools._data_store import load, version_of

TOOL_NAME = "run_configurator"
_DATA_FILE = "welding_settings"


VALID_SELECTORS = frozenset({
    "ranges",
    "gas_flow",
    "consumable_tension",
    "wire_sizes",
    "machine_controlled_note",
    "ctwd",
    "clearance",
    "safety_glass_shade",
})

VALID_PROCESSES = frozenset({"MIG", "TIG", "Stick", "FCAW"})


@dataclass
class ConfiguratorInputs:
    selector: str                                   # which sub-table to read
    process: str | None = None                      # needed for ranges + gas_flow
    input_voltage: str | None = None                # needed for ranges
    consumable_type: str | None = None              # needed for consumable_tension + gas_flow
    machine_model: str = "Vulcan OmniPro 220"


# ── Normalisers ─────────────────────────────────────────────────────────────

def _normalise_voltage(raw: str | None) -> str | None:
    if not raw:
        return None
    r = str(raw).lower().replace("/", " ").strip()
    if "120" in r: return "120 VAC"
    if "240" in r: return "240 VAC"
    return None


def _normalise_process(raw: str | None) -> str | None:
    if not raw:
        return None
    r = str(raw).strip().lower()
    if r in ("mig", "gmaw", "solid"):        return "MIG"
    if r in ("tig", "gtaw"):                 return "TIG"
    if r in ("stick", "smaw", "arc"):        return "Stick"
    if r in ("fcaw", "flux-cored", "flux core", "gasless"): return "FCAW"
    return None


def _normalise_consumable(raw: str | None) -> str | None:
    if not raw:
        return None
    r = str(raw).strip().lower()
    if "flux" in r:            return "Flux-Cored"
    if "solid" in r or "gas" in r or "gmaw" in r or r == "mig": return "Solid Core"
    if "tungsten" in r or r == "tig": return "Tungsten Electrode"
    return None


def _prov(sec: dict, data_file: str = _DATA_FILE) -> Provenance:
    return Provenance(
        source_doc=sec.get("source_doc", "owner-manual"),
        source_pages=[int(sec["source_page"])],
        source_sections=[sec["source_section"]],
        data_file=f"data/{data_file}.json",
        data_version=version_of(data_file),
    )


# ── Main ────────────────────────────────────────────────────────────────────

def run_configurator(inputs: ConfiguratorInputs) -> ToolResult:
    if inputs.selector not in VALID_SELECTORS:
        return ToolResult(
            status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
            error=ToolError(
                code="unknown_selector",
                message=f"Unknown selector '{inputs.selector}'. Supported: {sorted(VALID_SELECTORS)}.",
            ),
        )

    data = load(_DATA_FILE)

    # ── ranges: process + voltage required ─────────────────────────────────
    if inputs.selector == "ranges":
        process = _normalise_process(inputs.process)
        voltage = _normalise_voltage(inputs.input_voltage)
        if process is None or voltage is None:
            return ToolResult(
                status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
                error=ToolError(
                    code="missing_input",
                    message="`ranges` requires both `process` and `input_voltage`.",
                ),
            )
        sec = (data.get("ranges") or {}).get(process)
        if not sec:
            return ToolResult(
                status=MISS, tool_name=TOOL_NAME,
                error=ToolError(code="no_process", message=f"No ranges recorded for process '{process}'."),
            )
        current_range = (sec.get("welding_current_amps") or {}).get(voltage)
        if not current_range:
            return ToolResult(
                status=MISS, tool_name=TOOL_NAME,
                error=ToolError(code="no_voltage", message=f"No current range for {process} on {voltage}."),
            )
        payload = {
            "process": process,
            "input_voltage": voltage,
            "welding_current_amps": list(current_range),
            "wire_feed_speed_ipm": list(sec.get("wire_feed_speed_ipm") or []),
            "current_input_at_output": (sec.get("current_input_at_output") or {}).get(voltage),
            "input_voltage_options": list(sec.get("input_voltage_options") or []),
        }
        return ToolResult(status=HIT, tool_name=TOOL_NAME, payload=payload, provenance=_prov(sec))

    # ── gas_flow: process (+ optional consumable) ──────────────────────────
    if inputs.selector == "gas_flow":
        process = _normalise_process(inputs.process)
        if process is None:
            return ToolResult(
                status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
                error=ToolError(code="missing_input", message="`gas_flow` requires `process`."),
            )
        want_consumable = _normalise_consumable(inputs.consumable_type)
        for row in data.get("gas_flow") or []:
            if row["process"] != process:
                continue
            if want_consumable and want_consumable not in row.get("consumable_type", ""):
                continue
            payload = {
                "process":        row["process"],
                "consumable_type": row["consumable_type"],
                "scfh_min":       int(row["scfh_min"]),
                "scfh_max":       int(row["scfh_max"]),
                "notes":          row.get("notes"),
            }
            return ToolResult(status=HIT, tool_name=TOOL_NAME, payload=payload, provenance=_prov(row))
        return ToolResult(
            status=MISS, tool_name=TOOL_NAME,
            error=ToolError(code="no_match", message=f"No gas-flow window recorded for {process} / {want_consumable or 'any'}."),
        )

    # ── consumable_tension: consumable_type required ───────────────────────
    if inputs.selector == "consumable_tension":
        want = _normalise_consumable(inputs.consumable_type)
        if want is None:
            return ToolResult(
                status=INPUT_OUT_OF_RANGE, tool_name=TOOL_NAME,
                error=ToolError(code="missing_input", message="`consumable_tension` requires `consumable_type`."),
            )
        for row in data.get("consumable_tension") or []:
            if row["consumable_type"] == want:
                payload = {
                    "consumable_type": row["consumable_type"],
                    "feed_tensioner_range": list(row["feed_tensioner_range"]),
                    "notes": row.get("notes"),
                }
                return ToolResult(status=HIT, tool_name=TOOL_NAME, payload=payload, provenance=_prov(row))
        return ToolResult(
            status=MISS, tool_name=TOOL_NAME,
            error=ToolError(code="no_match", message=f"No tensioner setting for '{want}'."),
        )

    # ── wire_sizes (no input needed) ───────────────────────────────────────
    if inputs.selector == "wire_sizes":
        sec = data.get("wire_sizes") or {}
        if not sec:
            return ToolResult(status=MISS, tool_name=TOOL_NAME,
                              error=ToolError(code="missing_section", message="No wire_sizes section in data."))
        payload = {
            "solid_core_inches": list(sec.get("solid_core_inches") or []),
            "flux_cored_inches": list(sec.get("flux_cored_inches") or []),
            "notes": sec.get("notes"),
        }
        return ToolResult(status=HIT, tool_name=TOOL_NAME, payload=payload, provenance=_prov(sec))

    # ── machine_controlled_note (answers "what voltage for X thickness?") ──
    if inputs.selector == "machine_controlled_note":
        sec = data.get("material_thickness_notes") or {}
        if not sec:
            return ToolResult(status=MISS, tool_name=TOOL_NAME,
                              error=ToolError(code="missing_section", message="No material_thickness_notes in data."))
        payload = {
            "machine_controlled": bool(sec.get("machine_controlled")),
            "note": sec.get("note"),
        }
        return ToolResult(status=HIT, tool_name=TOOL_NAME, payload=payload, provenance=_prov(sec))

    # ── ctwd ───────────────────────────────────────────────────────────────
    if inputs.selector == "ctwd":
        sec = data.get("ctwd") or {}
        if not sec:
            return ToolResult(status=MISS, tool_name=TOOL_NAME,
                              error=ToolError(code="missing_section", message="No ctwd section in data."))
        payload = {
            "contact_tip_to_work_distance_max_in": sec.get("contact_tip_to_work_distance_max_in"),
            "notes": sec.get("notes"),
        }
        return ToolResult(status=HIT, tool_name=TOOL_NAME, payload=payload, provenance=_prov(sec))

    # ── clearance ──────────────────────────────────────────────────────────
    if inputs.selector == "clearance":
        sec = data.get("clearance") or {}
        if not sec:
            return ToolResult(status=MISS, tool_name=TOOL_NAME,
                              error=ToolError(code="missing_section", message="No clearance section in data."))
        payload = {
            "combustibles_clearance_radius_ft": sec.get("combustibles_clearance_radius_ft"),
            "combustibles_clearance_radius_m":  sec.get("combustibles_clearance_radius_m"),
            "notes": sec.get("notes"),
        }
        return ToolResult(status=HIT, tool_name=TOOL_NAME, payload=payload, provenance=_prov(sec))

    # ── safety_glass_shade ─────────────────────────────────────────────────
    if inputs.selector == "safety_glass_shade":
        sec = data.get("safety_glass_shade_minimum") or {}
        if not sec:
            return ToolResult(status=MISS, tool_name=TOOL_NAME,
                              error=ToolError(code="missing_section", message="No safety_glass_shade_minimum section."))
        payload = {
            "minimum_shade_number": sec.get("minimum_shade_number"),
            "notes": sec.get("notes"),
        }
        return ToolResult(status=HIT, tool_name=TOOL_NAME, payload=payload, provenance=_prov(sec))

    # Unreachable — selector already validated above.
    return ToolResult(  # pragma: no cover
        status=MISS, tool_name=TOOL_NAME,
        error=ToolError(code="not_implemented", message=f"Selector '{inputs.selector}' has no branch."),
    )

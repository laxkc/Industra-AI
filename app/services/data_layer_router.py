"""
Phase 2 — Deterministic Data Layer Router.

Before the answerer calls Claude, this router inspects the user's question
with a rule-first classifier.  If the question maps to a known numeric /
polarity / troubleshooting / safety intent, the router dispatches the
matching tool(s) under :mod:`app.tools`, collects any HITs, and returns a
compact ``DataLayerBlock`` that the answerer prepends to its context
string.

Effect on the answerer
----------------------
When a block is available, the answerer's system prompt is augmented with
one line:

    If the following DATA_LAYER_HITS section contains values, quote them
    verbatim and cite the listed source pages. Never invent alternative
    numeric values.

This is Phase 2's anti-hallucination mechanism: the model sees the exact
number + provenance before it writes anything.

Design rules
------------
* Pure rule-based classifier — zero LLM calls.  Latency budget: ~1 ms.
* Never raises.  Any exception inside a tool call is logged and skipped so
  the answerer fallback behaves normally.
* Returns ``None`` when nothing matched — signals "run the plain
  answerer path".
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Callable

from app.tools._base import ToolResult
from app.tools.lookup_polarity import PolarityInputs, lookup_polarity
from app.tools.lookup_safety import SafetyInputs, lookup_safety
from app.tools.lookup_troubleshooting import (
    TroubleshootingInputs,
    lookup_troubleshooting,
)
from app.tools.run_calculator import CalculatorInputs, run_calculator
from app.tools.run_configurator import ConfiguratorInputs, run_configurator

logger = logging.getLogger(__name__)


# ── Block returned to the answerer ───────────────────────────────────────────

@dataclass
class DataLayerBlock:
    """What the router passes back to the answerer."""
    intent: str                                  # "duty_cycle" | "polarity" | ...
    tool_results: list[ToolResult] = field(default_factory=list)
    rendered_text: str = ""                      # ready-to-prepend block for the context

    def has_hits(self) -> bool:
        return any(r.is_hit() for r in self.tool_results)

    def provenance_pages(self) -> list[int]:
        pages: list[int] = []
        for r in self.tool_results:
            if r.is_hit() and r.provenance:
                pages.extend(r.provenance.source_pages)
        return sorted(set(pages))


# ── Intent detectors ─────────────────────────────────────────────────────────

_Q_NORM = re.compile(r"\s+")


def _norm(q: str) -> str:
    return _Q_NORM.sub(" ", (q or "").strip().lower())


def _any(q: str, *patterns: str) -> bool:
    return any(p in q for p in patterns)


# Keep each detector small and explicit.  Order matters — duty cycle before
# generic "voltage", polarity before generic "settings", etc.

def _is_duty_cycle(q: str) -> bool:
    return _any(q, "duty cycle", "duration of use", "continuous use")


def _is_polarity(q: str) -> bool:
    # Primary polarity keywords.
    if _any(
        q,
        "polarity", "dcep", "dcen", "electrode positive",
        "electrode negative", "which socket", "ground clamp cable",
    ):
        return True
    # Phase Z — connection-diagram queries need the polarity lookup
    # because the ConnectionSpec builder derives the
    # electrode/ground socket labels from the polarity_matrix
    # entry.  Narrow patterns — require both a connection verb AND
    # a welding-equipment noun in the same query so we don't
    # hijack unrelated "plug in the welder" / "connect the cable"
    # setup questions.
    connection_verbs = ("connect", "hook up", "hook-up", "plug in", "wire up")
    equipment_nouns = ("torch", "gun", "electrode holder", "welding cable",
                        "ground clamp", "return lead", "mig gun", "tig torch")
    if any(v in q for v in connection_verbs) and any(n in q for n in equipment_nouns):
        return True
    if _any(q, "connection diagram", "cable routing diagram"):
        return True
    return False


def _is_gas_flow(q: str) -> bool:
    return _any(q, "scfh", "gas flow", "shielding gas flow", "cfh")


def _is_tension(q: str) -> bool:
    return _any(q, "feed tension", "tensioner", "drive roll tension", "wire tension")


def _is_safe_range(q: str) -> bool:
    return _any(q, "current range", "amperage range", "maximum amperage", "min current", "welding range")


def _is_machine_settings_lookup(q: str) -> bool:
    """Questions like 'what voltage for 1/4 steel?' — machine-controlled note.

    Matches when a settings noun (voltage / wire speed / wfs / settings /
    setup) appears anywhere in the same query as both a preposition
    ('for') and a material / thickness noun.  We don't require the
    noun-and-preposition to be adjacent because users phrase it many
    ways: "voltage for 1/4 steel", "what voltage should I use for 1/4
    inch steel", "settings for aluminum", etc.
    """
    has_setting_noun = _any(q, "voltage", "wire speed", "wfs", "settings", "setup")
    has_for = " for " in f" {q} "
    has_material = _any(q, "steel", "aluminum", "aluminium", "stainless",
                         "thickness", "material", "mild", "inch", '"')
    return has_setting_noun and has_for and has_material


def _is_safety(q: str) -> bool:
    return _any(
        q,
        "danger", "warning", "caution", "notice", "safety", "hazard",
        "ppe", "ventilat", "combustible", "fume", "shock", "extinguisher",
        "pacemaker", "outdoor", "grounding", "shade"
    )


def _is_troubleshooting(q: str) -> bool:
    return _any(
        q,
        "not feeding", "won't feed", "will not feed", "wire stops",
        "not welding", "won't weld", "arc won't", "no arc",
        "not working", "won't start", "does not function",
        "porosity", "spatter", "bird nest", "bird's nest", "birdnest",
        "burn through", "burn-through",
        "troubleshoot", "fix", "problem", "issue",
        "overheat", "lcd", "weak arc",
    )


# ── Input extractors ────────────────────────────────────────────────────────

_AMPS_RE = re.compile(r"(?<!\w)(\d{2,3}(?:\.\d+)?)\s*(?:a|amps|amperes|amperage)\b", re.I)
# Prefer explicit amperage tokens; fall back to bare "at 100" after a context keyword.
_AT_NUM_RE = re.compile(r"at\s+(\d{2,3}(?:\.\d+)?)\b", re.I)

_VOLTAGE_RE = re.compile(r"(?<!\w)(120|240)\s*(?:v|vac|volt)", re.I)

_PROCESS_PATTERNS = [
    ("FCAW",  re.compile(r"\b(fcaw|flux[-\s]?cor(?:ed)?)\b", re.I)),
    ("MIG",   re.compile(r"\b(mig|gmaw|solid[-\s]?core)\b", re.I)),
    ("TIG",   re.compile(r"\b(tig|gtaw|tungsten)\b", re.I)),
    ("Stick", re.compile(r"\b(stick|smaw|arc\s+weld)\b", re.I)),
]


def _extract_current_amps(q: str) -> float | None:
    m = _AMPS_RE.search(q)
    if m:
        return float(m.group(1))
    m = _AT_NUM_RE.search(q)
    if m:
        return float(m.group(1))
    return None


def _extract_voltage(q: str) -> str | None:
    m = _VOLTAGE_RE.search(q)
    if not m:
        return None
    return f"{m.group(1)} VAC"


def _extract_process(q: str) -> str | None:
    for name, pat in _PROCESS_PATTERNS:
        if pat.search(q):
            return name
    return None


def _extract_consumable(q: str) -> str | None:
    if re.search(r"flux[-\s]?cor", q, re.I): return "Flux-Cored"
    if re.search(r"solid", q, re.I):          return "Solid Core"
    if re.search(r"tungsten", q, re.I):       return "Tungsten Electrode"
    return None


# ── Dispatch table ──────────────────────────────────────────────────────────

def _dispatch_duty_cycle(q: str) -> tuple[str, list[ToolResult]]:
    process = _extract_process(q) or "MIG"
    voltage = _extract_voltage(q) or "240 VAC"
    amps = _extract_current_amps(q)
    results: list[ToolResult] = []
    if amps is not None:
        results.append(run_calculator(
            CalculatorInputs(calculator="duty_cycle",
                             process=process, input_voltage=voltage,
                             current_amps=amps)
        ))
    else:
        # No amperage — give the user the safe range + all rated points nearby.
        results.append(run_calculator(
            CalculatorInputs(calculator="safe_current_range",
                             process=process, input_voltage=voltage)
        ))
    return "duty_cycle", results


def _dispatch_polarity(q: str) -> tuple[str, list[ToolResult]]:
    process = _extract_process(q) or "MIG"
    consumable = _extract_consumable(q)
    return "polarity", [lookup_polarity(PolarityInputs(process=process, consumable_type=consumable))]


def _dispatch_gas_flow(q: str) -> tuple[str, list[ToolResult]]:
    process = _extract_process(q) or "MIG"
    return "gas_flow", [run_configurator(ConfiguratorInputs(selector="gas_flow", process=process))]


def _dispatch_tension(q: str) -> tuple[str, list[ToolResult]]:
    consumable = _extract_consumable(q) or "Solid Core"
    return "tension", [
        run_configurator(ConfiguratorInputs(selector="consumable_tension", consumable_type=consumable))
    ]


def _dispatch_safe_range(q: str) -> tuple[str, list[ToolResult]]:
    process = _extract_process(q) or "MIG"
    voltage = _extract_voltage(q) or "240 VAC"
    return "safe_range", [run_calculator(
        CalculatorInputs(calculator="safe_current_range", process=process, input_voltage=voltage)
    )]


def _dispatch_machine_settings(q: str) -> tuple[str, list[ToolResult]]:
    return "machine_settings_note", [
        run_configurator(ConfiguratorInputs(selector="machine_controlled_note"))
    ]


def _dispatch_safety(q: str) -> tuple[str, list[ToolResult]]:
    return "safety", [lookup_safety(SafetyInputs(mode="by_keyword", keyword=q, limit=3))]


def _dispatch_troubleshooting(q: str) -> tuple[str, list[ToolResult]]:
    process = _extract_process(q)
    return "troubleshooting", [
        lookup_troubleshooting(
            TroubleshootingInputs(mode="by_symptom", symptom=q,
                                  process_filter=process if process else None, limit=3)
        )
    ]


# Ordered rules.  First match wins.
_RULES: list[tuple[Callable[[str], bool], Callable[[str], tuple[str, list[ToolResult]]]]] = [
    (_is_duty_cycle,            _dispatch_duty_cycle),
    (_is_polarity,              _dispatch_polarity),
    (_is_gas_flow,              _dispatch_gas_flow),
    (_is_tension,               _dispatch_tension),
    (_is_safe_range,            _dispatch_safe_range),
    (_is_machine_settings_lookup, _dispatch_machine_settings),
    (_is_troubleshooting,       _dispatch_troubleshooting),
    (_is_safety,                _dispatch_safety),
]


# ── Rendering ───────────────────────────────────────────────────────────────

def _render_block(intent: str, results: list[ToolResult]) -> str:
    """
    Render a compact block the answerer can splice into its context string.

    Only HIT results are rendered.  MISS/OUT_OF_RANGE are rendered as a
    terse advisory so the answerer knows the question was checked but no
    row was found.
    """
    lines = [f"DATA_LAYER_HITS (intent={intent}):"]
    any_hit = False
    for r in results:
        if r.is_hit():
            any_hit = True
            pv = r.provenance
            pages = ",".join(str(p) for p in (pv.source_pages if pv else []))
            sections = "; ".join(pv.source_sections if pv else [])
            payload_json = _render_payload(r.payload or {})
            lines.append(
                f"- tool={r.tool_name} pages=[{pages}] sections=[{sections}]\n"
                f"  payload: {payload_json}"
            )
        else:
            err_code = r.error.code if r.error else "unknown"
            err_msg  = r.error.message if r.error else ""
            lines.append(f"- tool={r.tool_name} status={r.status.value} ({err_code}): {err_msg}")
    if not any_hit:
        lines.append("  (no authoritative row available — answer from retrieval only)")
    return "\n".join(lines)


def _render_payload(payload: dict) -> str:
    """
    Compact, deterministic one-line(ish) rendering suitable for a prompt.

    We avoid json.dumps(indent=…) because the answerer model handles flat
    key=value pairs better than nested JSON in these small blocks.
    """
    parts: list[str] = []
    for k, v in payload.items():
        if isinstance(v, list):
            if all(isinstance(x, dict) for x in v):
                # Nested dicts (e.g. troubleshooting rows) — render as bullet list
                bullets = "; ".join(
                    ", ".join(f"{kk}={vv}" for kk, vv in row.items())
                    for row in v
                )
                parts.append(f"{k}=[{bullets}]")
            else:
                parts.append(f"{k}={v}")
        elif isinstance(v, dict):
            inner = ", ".join(f"{kk}={vv}" for kk, vv in v.items())
            parts.append(f"{k}={{{inner}}}")
        else:
            parts.append(f"{k}={v}")
    return "; ".join(parts)


# ── Public entry point ──────────────────────────────────────────────────────

def route(question: str) -> DataLayerBlock | None:
    """
    Classify the question and dispatch the matching tool(s).

    Returns ``None`` when no rule matches — signal to the caller that it
    should run the plain retrieval + answerer path unchanged.
    """
    q = _norm(question)
    if not q:
        return None

    for detector, dispatch in _RULES:
        try:
            if not detector(q):
                continue
        except Exception:  # pragma: no cover — defensive
            logger.exception("Data-layer detector raised; skipping rule.")
            continue
        try:
            intent, results = dispatch(q)
        except Exception:  # pragma: no cover — defensive
            logger.exception("Data-layer dispatch raised for intent; skipping.")
            return None
        block = DataLayerBlock(
            intent=intent,
            tool_results=results,
            rendered_text=_render_block(intent, results),
        )
        return block

    return None

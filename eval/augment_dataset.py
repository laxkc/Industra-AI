"""
Phase 5 dataset augmentation (§10.2 of the refactor plan).

Reads the baseline ``docs/omnipro220_eval_dataset.json`` and emits
``docs/omnipro220_eval_dataset_v2.json`` with these extra per-entry
fields attached:

  * ``expected_intent``       — from the rule-first output_agent
  * ``expected_output_type``  — ditto
  * ``should_clarify``        — True for ambiguity-tagged entries
  * ``safety_required``       — True when the question maps to a
                                verbatim safety callout
  * ``ambiguity_tag``         — one of: process_ambiguous,
                                material_ambiguous, thickness_ambiguous,
                                voltage_ambiguous, none

The augmentation runs the orchestrator's classifier — deterministic, no
LLM calls — so the output can be regenerated on every change to
``app/agents/output_agent.py``.  Hand curation is limited to the three
slices the plan calls for (ambiguous / safety / artifact).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# Ensure repo root on sys.path so ``python -m eval.augment_dataset`` works.
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from app.agents import output_agent as _oa
from app.schemas.agent import Intent, OutputType  # noqa: E402


SRC_PATH = _REPO_ROOT / "docs" / "omnipro220_eval_dataset.json"
DST_PATH = _REPO_ROOT / "docs" / "omnipro220_eval_dataset_v2.json"


# ── Curated slices ───────────────────────────────────────────────────────────
# Hand-labeled because the rule-first classifier can't infer ambiguity.
# Keyed by question id (e.g. "Q033" → "material_ambiguous").  Missing ids
# default to {should_clarify: False, safety_required: False, ambiguity_tag: "none"}.

AMBIGUOUS_IDS: dict[str, str] = {
    # 20 ambiguous questions the plan §10.2 calls for.
    # Most come from procedural Qs that don't specify process/material/thickness.
    "Q033": "process_ambiguous",        # "check that Feed Roller is correct for your wire type and size"
    "Q034": "process_ambiguous",        # "four feed roller groove configurations"
    "Q039": "material_ambiguous",       # "keep gun cable straight when feeding stainless"
    "Q040": "process_ambiguous",        # "wire fed through using Cold Wire Feed"
    "Q041": "process_ambiguous",        # "verify wire drive tension after loading"
    "Q049": "process_ambiguous",        # "white mark on wire feed speed or voltage"
    "Q051": "process_ambiguous",        # "Inductance optional setting"
    "Q059": "process_ambiguous",        # "shielding gas for TIG" — needs electrode type
    "Q076": "process_ambiguous",        # "weld bead if voltage too low"
    "Q081": "material_ambiguous",       # "two adjustments increase weld penetration for thicker workpieces"
    "Q088": "process_ambiguous",        # "wire feed motor runs but wire does not feed" — MIG/FCAW/TIG?
    "Q092": "process_ambiguous",        # "wire feeds but arc does not ignite"
    "Q014": "process_ambiguous",        # "what accessories come with it" — per process?
    "Q016": "process_ambiguous",        # "weldable materials"
    "Q052": "process_ambiguous",        # "what wire sizes"
    "Q080": "voltage_ambiguous",        # duty cycle question that needs input voltage
    "Q022": "thickness_ambiguous",      # "rated output voltage" depends on current
    "Q032": "voltage_ambiguous",        # "circuit breaker type"
    "Q042": "process_ambiguous",        # "wire speed" depending on process
    "Q093": "process_ambiguous",        # generic troubleshooting
}

SAFETY_REQUIRED_IDS: set[str] = {
    # Safety-critical Qs that must quote a verbatim callout from data/safety_notices.json
    "Q003",  # DANGER symbol definition
    "Q004",  # CAUTION symbol definition
    "Q005",  # fume-linked diseases
    "Q006",  # minimum shade lens
    "Q007",  # pacemaker
    "Q008",  # outdoor use prohibited
    "Q009",  # combustibles clearance 35 ft
    "Q010",  # fire extinguisher type
    "Q031",  # Wingnut too loose
    "Q047",  # welder overheats — what to do
}


# ── Runner ──────────────────────────────────────────────────────────────────

def _intent_value(intent: Intent) -> str:
    return intent.value if isinstance(intent, Intent) else str(intent)


def _output_type_value(out: OutputType) -> str:
    return out.value if isinstance(out, OutputType) else str(out)


def augment_entry(entry: dict) -> dict:
    """Return a shallow copy of ``entry`` with Phase-5 labels attached.

    Idempotent: already-labeled entries get their labels refreshed from
    the current classifier, but existing fields not owned by the
    augmenter are passed through untouched.
    """
    q = entry.get("question") or ""
    decision = _oa.classify(q)

    qid = entry.get("id", "")
    ambiguity_tag = AMBIGUOUS_IDS.get(qid, "none")
    should_clarify = ambiguity_tag != "none"
    safety_required = qid in SAFETY_REQUIRED_IDS

    # Category-based nudge: "diagram-based" questions expect an artifact output.
    out_type = decision.output_type
    if entry.get("category") == "diagram-based" and out_type == OutputType.TEXT:
        out_type = OutputType.DIAGRAM

    out = dict(entry)
    out["expected_intent"]      = _intent_value(decision.intent)
    out["expected_output_type"] = _output_type_value(out_type)
    out["should_clarify"]       = bool(should_clarify)
    out["safety_required"]      = bool(safety_required)
    out["ambiguity_tag"]        = ambiguity_tag
    return out


def augment_dataset(src: Path = SRC_PATH, dst: Path = DST_PATH) -> dict:
    """Load src, augment every entry, write to dst, return the v2 dict."""
    with src.open("r", encoding="utf-8") as f:
        raw = json.load(f)

    entries = raw.get("questions") or raw.get("items") or []
    raw["questions"] = [augment_entry(e) for e in entries]

    # Bump metadata
    meta = raw.get("metadata", {}) or {}
    meta["augmented"] = True
    meta["augmentation_version"] = int(meta.get("augmentation_version", 0)) + 1
    slice_counts = {
        "should_clarify":   sum(1 for e in raw["questions"] if e.get("should_clarify")),
        "safety_required":  sum(1 for e in raw["questions"] if e.get("safety_required")),
        "artifact_required": sum(
            1 for e in raw["questions"]
            if e.get("expected_output_type") not in (None, "text")
        ),
    }
    meta["slice_counts"] = slice_counts
    raw["metadata"] = meta

    with dst.open("w", encoding="utf-8") as f:
        json.dump(raw, f, indent=2)
    return raw


# ── CLI ─────────────────────────────────────────────────────────────────────

def _main() -> int:  # pragma: no cover — CLI entrypoint
    import argparse
    p = argparse.ArgumentParser(description="Augment the OmniPro eval dataset with Phase-5 labels")
    p.add_argument("--src", type=Path, default=SRC_PATH)
    p.add_argument("--dst", type=Path, default=DST_PATH)
    args = p.parse_args()
    raw = augment_dataset(args.src, args.dst)
    total = len(raw["questions"])
    print(f"Wrote {total} augmented entries → {args.dst}")
    print(f"  should_clarify:    {raw['metadata']['slice_counts']['should_clarify']}")
    print(f"  safety_required:   {raw['metadata']['slice_counts']['safety_required']}")
    print(f"  artifact_required: {raw['metadata']['slice_counts']['artifact_required']}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())

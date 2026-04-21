"""Phase Z-14 — golden-case runner.

Drives 30 JSON-declared cases (10 connection + 8 setup + 12 technique)
against the spec builders + validator.  Adding a new case is a
one-JSON-object edit; no Python changes needed.

Each case specifies:
  * ``question`` — the raw user query;
  * ``evidence`` — chunks + optional data_hits;
  * ``expect``   — a tag (``confirm_spec`` / ``none``) plus assertions.

The runner loads all three JSON files and parametrises one test
function per kind.  Failures show the case id so ops can jump
straight to the offending row.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agents import output_agent as oa
from app.schemas.agent import Evidence, EvidenceChunk, EvidenceDataHit


_GOLDEN_DIR = Path(__file__).parent / "golden"


def _load(name: str) -> list[dict]:
    path = _GOLDEN_DIR / f"{name}.json"
    return json.loads(path.read_text())["cases"]


def _build_evidence(ev: dict) -> Evidence:
    chunks = [
        EvidenceChunk(
            chunk_id=c.get("chunk_id") or f"c{i+1}",
            chunk_type="text",
            page_number=int(c.get("page", 0)),
            section_heading=str(c.get("section", "")),
            text=str(c.get("text", "")),
            rrf_score=0.5,
        )
        for i, c in enumerate(ev.get("chunks", []))
    ]
    data_hits = [
        EvidenceDataHit(
            tool=str(h.get("tool", "")),
            payload=h.get("payload", {}) or {},
            source_pages=[int(h["page"])] if "page" in h else [],
            source_sections=[],
            data_file="",
            data_version=1,
        )
        for h in ev.get("data_hits", [])
    ]
    return Evidence(chunks=chunks, data_hits=data_hits)


def _assert_spec_matches(spec, expect: dict, case_id: str) -> None:
    if expect.get("kind") == "none":
        assert spec is None, f"{case_id}: expected no spec, got {spec!r}"
        return
    # "confirm_spec" — run the per-case assertions.
    assert spec is not None, f"{case_id}: expected spec, got None"

    # Common checks.
    if "confidence_min" in expect:
        assert spec.confidence >= expect["confidence_min"], (
            f"{case_id}: confidence {spec.confidence} below {expect['confidence_min']}"
        )

    # Kind-specific assertions.
    kinds = {c.kind for c in getattr(spec, "components", [])}
    if "components_count" in expect:
        assert len(spec.components) == expect["components_count"], (
            f"{case_id}: components_count {len(spec.components)} != {expect['components_count']}"
        )
    if "connections_min" in expect:
        assert len(spec.connections) >= expect["connections_min"]
    if "polarity" in expect:
        pol_edge = next(
            (c for c in spec.connections if c.polarity is not None), None,
        )
        assert pol_edge is not None, f"{case_id}: no polarity-bearing edge"
        assert pol_edge.polarity == expect["polarity"], (
            f"{case_id}: polarity {pol_edge.polarity!r} != {expect['polarity']!r}"
        )
    if "has_gas_train" in expect:
        got = "gas_bottle" in kinds
        assert got == expect["has_gas_train"], f"{case_id}: has_gas_train mismatch"
    if "has_wire_feeder" in expect:
        assert ("wire_feeder" in kinds) == expect["has_wire_feeder"]
    if "has_filler_rod" in expect:
        assert ("filler_rod" in kinds) == expect["has_filler_rod"]
    if "has_electrode" in expect:
        assert ("electrode" in kinds) == expect["has_electrode"]

    # Setup-specific.
    if "step_count" in expect:
        assert len(spec.steps) == expect["step_count"]
    if "step_count_min" in expect:
        assert len(spec.steps) >= expect["step_count_min"]
    if "has_labels" in expect:
        label_blob = " | ".join(s.label.lower() for s in spec.steps)
        for needle in expect["has_labels"]:
            assert needle.lower() in label_blob, f"{case_id}: label {needle!r} missing"
    if "max_label_words" in expect:
        for s in spec.steps:
            assert len(s.label.split()) <= expect["max_label_words"]

    # Technique-specific.
    if "has_numerics" in expect:
        assert bool(spec.numerics) == expect["has_numerics"]
    if "numerics_min" in expect:
        assert len(spec.numerics) >= expect["numerics_min"]
    if "angle_value" in expect:
        angles = [n.value for n in spec.numerics if n.quantity == "angle"]
        assert expect["angle_value"] in angles
    if "travel_speed_value" in expect:
        speeds = [n.value for n in spec.numerics if n.quantity == "travel_speed"]
        assert expect["travel_speed_value"] in speeds
    if "has_direction" in expect:
        assert (spec.direction is not None) == expect["has_direction"]
    if "direction_kind" in expect:
        assert spec.direction is not None
        assert spec.direction.kind == expect["direction_kind"]
    if "has_motion" in expect:
        assert (spec.motion is not None) == expect["has_motion"]
    if "motion_kind" in expect:
        assert spec.motion is not None
        assert spec.motion.kind == expect["motion_kind"]

    # Validator round-trip.
    if "validates" in expect:
        vr = oa.validate_spec(spec)
        assert vr.ok == expect["validates"], (
            f"{case_id}: validates={vr.ok}, expected {expect['validates']}; "
            f"failures={[f.code for f in vr.failures]}"
        )
        if "expected_failure_code" in expect:
            codes = {f.code for f in vr.failures}
            assert expect["expected_failure_code"] in codes


# ── Parametrised runners ───────────────────────────────────────────────────

@pytest.mark.parametrize("case", _load("connection"), ids=lambda c: c["id"])
def test_connection_golden_case(case: dict):
    ev = _build_evidence(case["evidence"])
    spec = oa.build_connection_spec(case["question"], ev)
    _assert_spec_matches(spec, case["expect"], case["id"])


@pytest.mark.parametrize("case", _load("setup"), ids=lambda c: c["id"])
def test_setup_golden_case(case: dict):
    ev = _build_evidence(case["evidence"])
    spec = oa.build_setup_spec(case["question"], ev)
    _assert_spec_matches(spec, case["expect"], case["id"])


@pytest.mark.parametrize("case", _load("technique"), ids=lambda c: c["id"])
def test_technique_golden_case(case: dict):
    ev = _build_evidence(case["evidence"])
    spec = oa.build_technique_spec(case["question"], ev)
    _assert_spec_matches(spec, case["expect"], case["id"])


# ── Count / coverage pin ──────────────────────────────────────────────────

def test_golden_case_counts_match_plan():
    """Plan §16 scope: 10 connection + 8 setup + 12 technique = 30."""
    assert len(_load("connection")) == 10
    assert len(_load("setup")) == 8
    assert len(_load("technique")) == 12

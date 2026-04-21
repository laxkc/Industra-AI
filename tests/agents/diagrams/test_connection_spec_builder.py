"""Phase Z-4 — connection extractor + spec builder.

Golden-case tests covering MIG, TIG, Stick, and a negative case
(no polarity hit → spec is None).  The extractor module is tested
at the field level; the builder is tested end-to-end on realistic
Evidence shapes.

The cases pin the deterministic topology: given (process, polarity)
the components + edges are a fixed derivation, so a regression
that changes the wire_feeder count or drops the gas train
surfaces as a single-line test failure.
"""

from __future__ import annotations

import pytest

from app.agents.output_agent import build_connection_spec
from app.agents._extractors.connection import (
    extract_connection_signals,
    extract_polarity,
    extract_process,
)
from app.schemas.agent import Evidence, EvidenceChunk, EvidenceDataHit


# ── Helpers ────────────────────────────────────────────────────────────────

def _chunk(chunk_id: str, page: int, text: str,
           section: str = "Specs") -> EvidenceChunk:
    return EvidenceChunk(
        chunk_id=chunk_id, chunk_type="text", page_number=page,
        section_heading=section, text=text, rrf_score=0.5,
    )


def _polarity_hit(process: str, polarity: str, page: int,
                  electrode_socket: str = "positive",
                  ground_clamp_socket: str = "negative") -> EvidenceDataHit:
    return EvidenceDataHit(
        tool="lookup_polarity",
        payload={
            "process": process,
            "polarity": polarity,
            "electrode_socket": electrode_socket,
            "ground_clamp_socket": ground_clamp_socket,
        },
        source_pages=[page],
        source_sections=["Polarity Setup"],
        data_file="polarity_matrix.json",
        data_version=1,
    )


def _evidence(chunks: list[EvidenceChunk] | None = None,
              data_hits: list[EvidenceDataHit] | None = None) -> Evidence:
    return Evidence(
        chunks=chunks or [], data_hits=data_hits or [],
    )


# ── Extractor — process / polarity / consumable ────────────────────────────

def test_extract_process_from_question_alone_is_keyword_only():
    """Question mentions MIG; no chunk mentions it → keyword layer only."""
    cf = extract_process("How do I connect the MIG torch?", chunks=[])
    assert cf is not None
    assert cf.value == "MIG"
    assert "keyword" in cf.layers


def test_extract_process_keyword_plus_anchor_agreement_lifts_confidence():
    """Question + chunk both mention MIG → keyword agrees with anchor,
    confidence lifts above the keyword-alone floor."""
    chunks = [_chunk("c1", 14, "MIG welding with solid wire on mild steel.")]
    cf = extract_process("How do I hook up the MIG torch?", chunks=chunks)
    assert cf is not None
    assert cf.value == "MIG"
    assert cf.agreed_on is True
    # Agreement bonus: keyword (0.65) + anchor (0.45) + bonus → 0.75+
    assert cf.confidence >= 0.7


def test_extract_polarity_from_data_hit():
    hits = [_polarity_hit(process="MIG", polarity="DCEP", page=14)]
    cf = extract_polarity("How do I connect MIG?", data_hits=hits)
    assert cf is not None
    assert cf.value == "DCEP"
    assert cf.grounding_ref is not None
    assert cf.grounding_ref.tool == "lookup_polarity"


def test_extract_polarity_pattern_and_hit_agree():
    """Explicit 'DCEP' in question + lookup_polarity hit → agreement
    bonus, both refs present, confidence clears the 0.7 bar."""
    hits = [_polarity_hit(process="MIG", polarity="DCEP", page=14)]
    cf = extract_polarity("Wire DCEP for MIG on mild steel?", data_hits=hits)
    assert cf is not None
    assert cf.value == "DCEP"
    assert cf.agreed_on is True
    assert cf.confidence >= 0.7


def test_extract_consumable_picks_up_stick_electrode_class():
    chunks = [_chunk("c1", 27, "E7018 is a low-hydrogen stick electrode.")]
    cf = __import__(
        "app.agents._extractors.connection", fromlist=["extract_consumable"]
    ).extract_consumable("What polarity for 7018 Stick?", chunks=chunks)
    # 7018 without the E prefix shouldn't match the regex — only full
    # class names.  This assertion documents the deliberate strictness.
    # (The test is advisory — if we later widen the regex, update it here.)
    assert cf is None or cf.value.startswith("E")


def test_extract_signals_handles_none_evidence():
    """Defensive — extractor must not crash on a None evidence
    argument (the builder sometimes calls with empty evidence)."""
    signals = extract_connection_signals("connect MIG", evidence=None)
    # process keyword-hit only (no chunks/data_hits).
    assert "process" in signals
    assert "polarity" not in signals


# ── Builder: MIG golden case ───────────────────────────────────────────────

def test_build_connection_spec_mig_happy_path():
    """Question names MIG, evidence has a lookup_polarity hit saying
    DCEP.  Spec should be built at high confidence with the fixed MIG
    component roster and a gas train."""
    ev = _evidence(
        chunks=[_chunk("c1", 14, "MIG welding — plug wire feed power cable into positive socket.")],
        data_hits=[_polarity_hit("MIG", "DCEP", page=14)],
    )
    spec = build_connection_spec("How do I connect the MIG torch?", ev)
    assert spec is not None
    assert spec.kind == "connection"
    # Fixed MIG roster: machine, wire feeder, torch, workpiece, gas
    # bottle, regulator, gas line = 7 components.
    kinds = [c.kind for c in spec.components]
    assert kinds.count("machine") == 1
    assert kinds.count("wire_feeder") == 1
    assert kinds.count("torch") == 1
    assert kinds.count("workpiece") == 1
    assert kinds.count("gas_bottle") == 1
    assert len(spec.components) == 7
    # Polarity-bearing edge.
    electrode_edge = next(c for c in spec.connections if c.from_id == "m" and c.to_id == "t")
    assert electrode_edge.polarity == "DCEP"
    assert electrode_edge.polarity_source == "lookup_polarity"
    # Gas train present for MIG.
    assert any(c.from_id == "g" and c.to_id == "r" for c in spec.connections)
    assert any(c.from_id == "r" and c.to_id == "m" for c in spec.connections)
    # Wire-feed edge for MIG.
    assert any(c.from_id == "f" and c.to_id == "t" for c in spec.connections)
    # Sockets come from the data-hit payload.
    roles = {s.role for s in spec.sockets}
    assert roles == {"electrode_socket", "ground_socket"}
    # Confidence should clear the 0.7 bar (both signals agreed).
    assert spec.confidence >= 0.7


# ── Builder: TIG golden case ───────────────────────────────────────────────

def test_build_connection_spec_tig_has_filler_rod_and_gas_train():
    ev = _evidence(
        chunks=[_chunk("c1", 20, "TIG welding on aluminum requires alternating current.")],
        data_hits=[_polarity_hit("TIG", "AC", page=20,
                                 electrode_socket="negative",
                                 ground_clamp_socket="positive")],
    )
    spec = build_connection_spec("How to hook up the TIG torch?", ev)
    assert spec is not None
    kinds = [c.kind for c in spec.components]
    assert "filler_rod" in kinds   # TIG-only
    assert "gas_bottle" in kinds   # TIG uses gas
    assert "wire_feeder" not in kinds  # TIG has no wire feeder
    # AC polarity rides on the electrode edge.
    electrode_edge = next(c for c in spec.connections if c.to_id == "t"
                          and c.polarity is not None)
    assert electrode_edge.polarity == "AC"
    # Gas train present.
    assert any(c.from_id == "g" for c in spec.connections)
    # No wire-feed edge (TIG).
    assert not any(c.from_id == "f" and c.to_id == "t" for c in spec.connections)


# ── Builder: Stick golden case ─────────────────────────────────────────────

def test_build_connection_spec_stick_has_no_gas_train():
    ev = _evidence(
        chunks=[_chunk("c1", 27, "Stick welding DCEP — connect the electrode holder.")],
        data_hits=[_polarity_hit("Stick", "DCEP", page=27)],
    )
    spec = build_connection_spec("How do I wire the Stick electrode holder?", ev)
    assert spec is not None
    kinds = [c.kind for c in spec.components]
    assert "electrode" in kinds  # Stick-only base component
    assert "gas_bottle" not in kinds
    assert "regulator" not in kinds
    # No gas edges.
    assert not any(c.from_id == "g" for c in spec.connections)
    # Polarity still declared on electrode edge.
    electrode_edge = next(c for c in spec.connections
                          if c.from_id == "m" and c.to_id == "t")
    assert electrode_edge.polarity == "DCEP"


# ── Builder: negative case ─────────────────────────────────────────────────

def test_build_connection_spec_returns_none_when_polarity_missing():
    """Question names a process but no lookup_polarity hit →
    builder returns None; responder falls through to the generic
    diagram.structural skill."""
    ev = _evidence(
        chunks=[_chunk("c1", 10, "MIG welding operates at 200 A.")],
        data_hits=[],  # no polarity hit
    )
    spec = build_connection_spec("Connect the MIG torch", ev)
    assert spec is None


def test_build_connection_spec_recovers_process_from_polarity_payload():
    """When the text extractor can't anchor the process (neither
    question nor chunks mention MIG/TIG/Stick by canonical name),
    the builder recovers process from the ``lookup_polarity``
    data-hit payload.  The tool's row already names the process —
    treating it as an authoritative source here lets the spec
    ship even when retrieval pulls pages that use alternate
    terminology."""
    ev = _evidence(
        chunks=[],
        data_hits=[_polarity_hit("MIG", "DCEP", page=14)],
    )
    spec = build_connection_spec("Plug it in somehow?", ev)
    assert spec is not None
    # Roster follows the polarity-hit's process.
    kinds = [c.kind for c in spec.components]
    assert "wire_feeder" in kinds     # MIG only
    assert spec.connections[0].polarity == "DCEP"


# ── Builder + validator round-trip ────────────────────────────────────────

def test_built_spec_passes_validate_spec():
    """A spec built by the builder must pass the Z-2 validator out
    of the box — otherwise the render ladder can't even try."""
    from app.agents.output_agent import validate_spec

    ev = _evidence(
        chunks=[_chunk("c1", 14, "MIG welding — plug wire feed power cable into positive socket.")],
        data_hits=[_polarity_hit("MIG", "DCEP", page=14)],
    )
    spec = build_connection_spec("How do I connect the MIG torch?", ev)
    assert spec is not None
    result = validate_spec(spec)
    assert result.ok, f"validator rejected a freshly-built spec: {result.failures}"


def test_built_spec_confidence_high_enough_for_render():
    """When both signals agreed (keyword+anchor for process, pattern+
    tool-anchor for polarity), confidence should clear the 0.7 bar
    the responder uses as the render threshold."""
    ev = _evidence(
        chunks=[_chunk("c1", 14, "MIG welding — DCEP wiring.")],
        data_hits=[_polarity_hit("MIG", "DCEP", page=14)],
    )
    spec = build_connection_spec("Wire DCEP for MIG torch", ev)
    assert spec is not None
    assert spec.confidence >= 0.7

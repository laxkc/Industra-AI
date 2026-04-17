"""
Tests for app.services.data_layer_router — the rule-first intent classifier
that dispatches queries to app.tools.*.
"""

from __future__ import annotations

import pytest

from app.services import data_layer_router as r


# ── Pure classifier tests (happy paths) ──────────────────────────────────────

def test_duty_cycle_intent_detected():
    block = r.route("What is the MIG duty cycle at 200 A on 240 VAC?")
    assert block is not None
    assert block.intent == "duty_cycle"
    assert block.has_hits()


def test_duty_cycle_hit_carries_correct_numbers():
    # Q017: 200 A / 240 VAC → 25% DC
    block = r.route("What is the MIG duty cycle at 200 A on 240 VAC?")
    hit = next(t for t in block.tool_results if t.is_hit())
    assert hit.payload["duty_cycle_percent"] == 25
    assert 7 in block.provenance_pages()


def test_duty_cycle_without_amperage_returns_safe_range():
    block = r.route("What is the duty cycle at MIG on 240 VAC?")
    # No amperage mentioned → falls back to safe_current_range
    hit = next(t for t in block.tool_results if t.is_hit())
    assert "min_amps" in hit.payload
    assert "max_amps" in hit.payload


def test_polarity_intent_detected_for_mig_solid():
    block = r.route("What polarity setup is required for Solid Core MIG welding?")
    assert block.intent == "polarity"
    hit = next(t for t in block.tool_results if t.is_hit())
    assert hit.payload["polarity"] == "DCEP"


def test_polarity_intent_detected_for_flux_cored():
    block = r.route("What polarity is required for flux-cored wire welding?")
    assert block.intent == "polarity"
    hit = next(t for t in block.tool_results if t.is_hit())
    assert hit.payload["polarity"] == "DCEN"


def test_gas_flow_intent_returns_20_to_30_scfh_for_mig():
    block = r.route("What SCFH should I set for MIG shielding gas flow?")
    assert block.intent == "gas_flow"
    hit = next(t for t in block.tool_results if t.is_hit())
    assert hit.payload["scfh_min"] == 20
    assert hit.payload["scfh_max"] == 30


def test_tension_intent_returns_3_to_5_for_solid():
    block = r.route("What is the recommended feed tensioner setting for solid wire?")
    assert block.intent == "tension"
    hit = next(t for t in block.tool_results if t.is_hit())
    assert hit.payload["feed_tensioner_range"] == [3, 5]


def test_tension_intent_returns_2_to_3_for_flux_cored():
    block = r.route("What feed tension should I use for flux-cored wire?")
    hit = next(t for t in block.tool_results if t.is_hit())
    assert hit.payload["feed_tensioner_range"] == [2, 3]


def test_safe_range_intent_returns_envelope():
    block = r.route("What is the welding current range for MIG on 240 VAC?")
    assert block.intent == "safe_range"
    hit = next(t for t in block.tool_results if t.is_hit())
    assert hit.payload["min_amps"] == 30
    assert hit.payload["max_amps"] == 220


def test_machine_settings_lookup_returns_machine_controlled_note():
    block = r.route("What voltage should I use for 1/4 inch steel in MIG?")
    assert block.intent == "machine_settings_note"
    hit = next(t for t in block.tool_results if t.is_hit())
    assert hit.payload["machine_controlled"] is True


def test_troubleshooting_intent_for_wire_not_feeding():
    block = r.route("My wire is not feeding, what should I check?")
    assert block.intent == "troubleshooting"
    hit = next(t for t in block.tool_results if t.is_hit())
    matches = hit.payload["matches"]
    assert any("wire" in m["symptom"].lower() for m in matches)


def test_troubleshooting_intent_for_birdnest():
    block = r.route("Why is there a bird's nest in my wire feeder?")
    assert block.intent == "troubleshooting"
    hit = next(t for t in block.tool_results if t.is_hit())
    assert any(m["key"] == "birds_nest" for m in hit.payload["matches"])


def test_safety_intent_for_fume_question():
    block = r.route("What are the health hazards from welding fumes?")
    assert block.intent == "safety"
    assert block.has_hits()


def test_safety_intent_for_combustibles():
    block = r.route("How far must combustibles be from the work area?")
    assert block.intent == "safety"
    hit = next(t for t in block.tool_results if t.is_hit())
    text = "".join(m["text_verbatim"] for m in hit.payload["matches"])
    assert "35 feet" in text


# ── No-match paths ──────────────────────────────────────────────────────────

def test_no_match_returns_none():
    block = r.route("What is the product name of this welder?")
    assert block is None


def test_empty_question_returns_none():
    assert r.route("") is None
    assert r.route("   ") is None


# ── Extractor edge cases ─────────────────────────────────────────────────────

@pytest.mark.parametrize("q, amps", [
    ("duty cycle at 100 A on 120 VAC", 100),
    ("duty cycle at 100A on 120 VAC",  100),
    ("duty cycle at 200 amps on 240 VAC", 200),
    ("duty cycle for 150 amperage on 240 VAC", 150),
])
def test_amperage_extractor_variants(q, amps):
    extracted = r._extract_current_amps(r._norm(q))
    assert extracted == float(amps)


def test_amperage_without_units_still_caught_via_at_number_pattern():
    # "at 200" after context keyword still yields 200
    extracted = r._extract_current_amps(r._norm("duty cycle at 200 on 240 VAC"))
    assert extracted == 200.0


@pytest.mark.parametrize("q, volts", [
    ("on 120 VAC",      "120 VAC"),
    ("120V input",      "120 VAC"),
    ("using 240 V",     "240 VAC"),
    ("at 240VAC",       "240 VAC"),
])
def test_voltage_extractor_variants(q, volts):
    assert r._extract_voltage(r._norm(q)) == volts


def test_process_extractor_prefers_fcaw_over_mig_for_flux_cored():
    # "flux-cored" should match FCAW, not MIG
    assert r._extract_process(r._norm("flux-cored welding")) == "FCAW"


@pytest.mark.parametrize("q, proc", [
    ("mig welding",        "MIG"),
    ("gmaw welding",       "MIG"),
    ("tig torch",          "TIG"),
    ("stick electrode",    "Stick"),
    ("smaw procedure",     "Stick"),
])
def test_process_extractor_variants(q, proc):
    assert r._extract_process(r._norm(q)) == proc


# ── Rendering / block shape ─────────────────────────────────────────────────

def test_rendered_block_names_intent_and_tool():
    block = r.route("What is the MIG duty cycle at 200 A on 240 VAC?")
    assert "intent=duty_cycle" in block.rendered_text
    assert "tool=run_calculator" in block.rendered_text


def test_has_hits_reflects_tool_results():
    block = r.route("What is the MIG duty cycle at 200 A on 240 VAC?")
    assert block.has_hits() is True


def test_provenance_pages_dedups_and_sorts():
    block = r.route("Why is my wire not feeding?")
    pages = block.provenance_pages()
    # Pages should be sorted, unique ints
    assert pages == sorted(pages)
    assert len(pages) == len(set(pages))

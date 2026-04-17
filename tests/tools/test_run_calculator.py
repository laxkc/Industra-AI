"""
Unit tests for app.tools.run_calculator — pure Python, no I/O beyond the
bundled data/duty_cycle_curves.json.
"""

from __future__ import annotations

import pytest

from app.tools._base import HIT, INPUT_OUT_OF_RANGE, MISS
from app.tools.run_calculator import CalculatorInputs, run_calculator


# ── Happy path against eval ground truth ─────────────────────────────────────

@pytest.mark.parametrize("amps, voltage, expected_pct", [
    (100, "120 VAC", 40),   # Q045
    (75,  "120 VAC", 100),  # p7 row
    (200, "240 VAC", 25),   # Q017
    (115, "240 VAC", 100),  # Q046
])
def test_mig_duty_cycle_hits_match_eval(amps, voltage, expected_pct):
    r = run_calculator(CalculatorInputs(
        calculator="duty_cycle", process="MIG",
        input_voltage=voltage, current_amps=amps,
    ))
    assert r.is_hit(), f"expected HIT, got {r.status}"
    assert r.payload["duty_cycle_percent"] == expected_pct
    assert r.payload["approximate_match"] is False
    assert r.provenance is not None
    assert r.provenance.source_pages, "provenance missing source_pages"


def test_rest_minutes_derives_from_duty_cycle():
    r = run_calculator(CalculatorInputs(
        calculator="duty_cycle", process="MIG",
        input_voltage="120 VAC", current_amps=100,
    ))
    assert r.payload["rest_minutes"] == 6
    assert r.payload["welding_minutes"] == 4
    assert r.payload["window_minutes"] == 10


# ── Non-exact amperage → MISS with suggestions ──────────────────────────────

def test_non_rated_amperage_returns_miss_with_suggestions():
    r = run_calculator(CalculatorInputs(
        calculator="duty_cycle", process="MIG",
        input_voltage="240 VAC", current_amps=150,
    ))
    assert r.status == MISS
    assert r.error.code == "no_exact_rated_point"
    assert len(r.error.suggestions) >= 1
    # Suggestions should be the nearest rated points (115 and 200)
    currents = [s["current_amps"] for s in r.error.suggestions]
    assert 115 in currents or 200 in currents


# ── Out of range ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("amps, voltage", [
    (500, "240 VAC"),
    (10,  "240 VAC"),
    (300, "120 VAC"),
])
def test_amperage_outside_rated_envelope_returns_out_of_range(amps, voltage):
    r = run_calculator(CalculatorInputs(
        calculator="duty_cycle", process="MIG",
        input_voltage=voltage, current_amps=amps,
    ))
    assert r.status == INPUT_OUT_OF_RANGE
    assert r.error.code == "current_out_of_range"


def test_nonnumeric_amperage_returns_bad_current():
    r = run_calculator(CalculatorInputs(
        calculator="duty_cycle", process="MIG",
        input_voltage="240 VAC", current_amps="lots",  # type: ignore[arg-type]
    ))
    assert r.status == INPUT_OUT_OF_RANGE
    assert r.error.code == "bad_current"


# ── Unknown enums ───────────────────────────────────────────────────────────

def test_unknown_calculator_is_input_error():
    r = run_calculator(CalculatorInputs(
        calculator="banana", process="MIG",
        input_voltage="240 VAC", current_amps=100,
    ))
    assert r.status == INPUT_OUT_OF_RANGE
    assert r.error.code == "unknown_calculator"


def test_unknown_process_is_input_error():
    r = run_calculator(CalculatorInputs(
        calculator="duty_cycle", process="laser",
        input_voltage="240 VAC", current_amps=100,
    ))
    assert r.status == INPUT_OUT_OF_RANGE
    assert r.error.code == "unknown_process"


def test_unknown_voltage_is_input_error():
    r = run_calculator(CalculatorInputs(
        calculator="duty_cycle", process="MIG",
        input_voltage="480 VAC", current_amps=100,
    ))
    assert r.status == INPUT_OUT_OF_RANGE
    assert r.error.code == "unknown_voltage"


# ── Voltage normalisation ───────────────────────────────────────────────────

@pytest.mark.parametrize("raw", ["120 VAC", "120V", "120 V", "120/60Hz", "120VAC"])
def test_voltage_normalises_to_canonical(raw):
    r = run_calculator(CalculatorInputs(
        calculator="duty_cycle", process="MIG",
        input_voltage=raw, current_amps=100,
    ))
    assert r.is_hit()
    assert r.payload["input_voltage"] == "120 VAC"


# ── safe_current_range ──────────────────────────────────────────────────────

def test_safe_current_range_returns_envelope():
    r = run_calculator(CalculatorInputs(
        calculator="safe_current_range", process="MIG", input_voltage="240 VAC",
    ))
    assert r.is_hit()
    assert r.payload["min_amps"] == 30
    assert r.payload["max_amps"] == 220


def test_safe_current_range_requires_no_amperage():
    r = run_calculator(CalculatorInputs(
        calculator="safe_current_range", process="Stick", input_voltage="120 VAC",
    ))
    assert r.is_hit()
    assert r.payload["max_amps"] == 85


# ── Missing current_amps when required ──────────────────────────────────────

def test_duty_cycle_without_current_amps_is_input_error():
    r = run_calculator(CalculatorInputs(
        calculator="duty_cycle", process="MIG",
        input_voltage="240 VAC", current_amps=None,
    ))
    assert r.status == INPUT_OUT_OF_RANGE
    assert r.error.code == "missing_current"


# ── ToolResult serialization ────────────────────────────────────────────────

def test_tool_result_to_dict_is_json_serialisable():
    import json
    r = run_calculator(CalculatorInputs(
        calculator="duty_cycle", process="MIG",
        input_voltage="240 VAC", current_amps=200,
    ))
    d = r.to_dict()
    assert d["status"] == "hit"
    assert d["tool"] == "run_calculator"
    assert "provenance" in d
    # Round-trips through json without error
    json.dumps(d)

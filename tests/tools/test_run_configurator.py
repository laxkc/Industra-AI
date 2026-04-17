"""
Tests for app.tools.run_configurator — settings / gas-flow / tension /
wire-size / machine-controlled-note selectors.
"""

from __future__ import annotations

import pytest

from app.tools._base import HIT, INPUT_OUT_OF_RANGE, MISS
from app.tools.run_configurator import ConfiguratorInputs, run_configurator


# ── ranges selector ─────────────────────────────────────────────────────────

def test_ranges_mig_240():
    r = run_configurator(ConfiguratorInputs(
        selector="ranges", process="MIG", input_voltage="240 VAC"))
    assert r.is_hit()
    assert r.payload["welding_current_amps"] == [30, 220]
    assert r.payload["wire_feed_speed_ipm"] == [50, 500]
    assert r.provenance.source_pages == [7]


def test_ranges_requires_both_process_and_voltage():
    r = run_configurator(ConfiguratorInputs(selector="ranges", process="MIG"))
    assert r.status == INPUT_OUT_OF_RANGE
    assert r.error.code == "missing_input"


def test_ranges_stick_120_max_is_85():
    r = run_configurator(ConfiguratorInputs(
        selector="ranges", process="Stick", input_voltage="120 VAC"))
    assert r.is_hit()
    assert r.payload["welding_current_amps"] == [30, 85]


# ── gas_flow selector ───────────────────────────────────────────────────────

def test_gas_flow_mig_is_20_to_30_scfh():
    # Q048 ground truth
    r = run_configurator(ConfiguratorInputs(selector="gas_flow", process="MIG"))
    assert r.is_hit()
    assert r.payload["scfh_min"] == 20
    assert r.payload["scfh_max"] == 30
    assert r.provenance.source_pages == [20]


def test_gas_flow_tig_is_10_to_25_scfh():
    r = run_configurator(ConfiguratorInputs(selector="gas_flow", process="TIG"))
    assert r.is_hit()
    assert r.payload["scfh_min"] == 10
    assert r.payload["scfh_max"] == 25


def test_gas_flow_fcaw_is_zero():
    r = run_configurator(ConfiguratorInputs(selector="gas_flow", process="FCAW"))
    assert r.is_hit()
    assert r.payload["scfh_min"] == 0
    assert r.payload["scfh_max"] == 0


def test_gas_flow_requires_process():
    r = run_configurator(ConfiguratorInputs(selector="gas_flow"))
    assert r.status == INPUT_OUT_OF_RANGE


# ── consumable_tension ──────────────────────────────────────────────────────

def test_tension_solid_wire_is_3_to_5():
    # Q038 ground truth
    r = run_configurator(ConfiguratorInputs(
        selector="consumable_tension", consumable_type="Solid Core"))
    assert r.is_hit()
    assert r.payload["feed_tensioner_range"] == [3, 5]


def test_tension_flux_cored_is_2_to_3():
    r = run_configurator(ConfiguratorInputs(
        selector="consumable_tension", consumable_type="Flux-Cored"))
    assert r.is_hit()
    assert r.payload["feed_tensioner_range"] == [2, 3]


def test_tension_requires_consumable():
    r = run_configurator(ConfiguratorInputs(selector="consumable_tension"))
    assert r.status == INPUT_OUT_OF_RANGE


# ── wire_sizes ──────────────────────────────────────────────────────────────

def test_wire_sizes_lists_solid_and_flux_cored():
    r = run_configurator(ConfiguratorInputs(selector="wire_sizes"))
    assert r.is_hit()
    assert "0.025" in r.payload["solid_core_inches"]
    assert "0.045" in r.payload["flux_cored_inches"]


# ── machine_controlled_note ─────────────────────────────────────────────────

def test_machine_controlled_note_flags_no_invented_numbers():
    """Answers questions like 'what voltage for 1/4 steel?' with 'machine_controlled=True'."""
    r = run_configurator(ConfiguratorInputs(selector="machine_controlled_note"))
    assert r.is_hit()
    assert r.payload["machine_controlled"] is True
    assert "Auto Weld" in r.payload["note"]


# ── ctwd ────────────────────────────────────────────────────────────────────

def test_ctwd_reports_half_inch_max():
    r = run_configurator(ConfiguratorInputs(selector="ctwd"))
    assert r.is_hit()
    assert r.payload["contact_tip_to_work_distance_max_in"] == 0.5
    assert r.provenance.source_pages == [22]


# ── clearance ───────────────────────────────────────────────────────────────

def test_clearance_is_35_ft():
    # Q009 ground truth
    r = run_configurator(ConfiguratorInputs(selector="clearance"))
    assert r.is_hit()
    assert r.payload["combustibles_clearance_radius_ft"] == 35


# ── safety_glass_shade ──────────────────────────────────────────────────────

def test_safety_glass_shade_is_minimum_10():
    # Q006 ground truth
    r = run_configurator(ConfiguratorInputs(selector="safety_glass_shade"))
    assert r.is_hit()
    assert r.payload["minimum_shade_number"] == 10


# ── Unknown selector ────────────────────────────────────────────────────────

def test_unknown_selector_is_input_error():
    r = run_configurator(ConfiguratorInputs(selector="mystery"))
    assert r.status == INPUT_OUT_OF_RANGE
    assert r.error.code == "unknown_selector"


# ── Process normalisation ───────────────────────────────────────────────────

@pytest.mark.parametrize("raw", ["MIG", "mig", "gmaw", "GMAW", "solid"])
def test_process_normaliser_accepts_aliases(raw):
    r = run_configurator(ConfiguratorInputs(selector="gas_flow", process=raw))
    # "solid" maps to MIG (solid core), which has a gas_flow entry
    assert r.is_hit()
    assert r.payload["process"] == "MIG"

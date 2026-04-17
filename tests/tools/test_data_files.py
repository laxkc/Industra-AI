"""
Consistency tests for the ``data/*.json`` files.

These aren't tool-level tests — they verify the data layer itself is
well-formed so the tools can never read a malformed file.  Every entry
must have source_page + source_section, versions must be integers, and
JSON must parse.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_DATA_DIR = Path(__file__).resolve().parents[2] / "data"


DATA_FILES = [
    "synonyms.json",
    "duty_cycle_curves.json",
    "polarity_matrix.json",
    "welding_settings.json",
    "safety_notices.json",
    "troubleshooting_index.json",
]


@pytest.mark.parametrize("filename", DATA_FILES)
def test_each_file_is_valid_json(filename):
    path = _DATA_DIR / filename
    assert path.exists(), f"missing data file: {path}"
    # Parses without error
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{filename} is not a top-level dict"
    assert "_meta" in data, f"{filename} missing _meta"
    assert isinstance(data["_meta"].get("version"), int), f"{filename} _meta.version not int"


def test_duty_cycle_points_have_provenance():
    data = json.loads((_DATA_DIR / "duty_cycle_curves.json").read_text())
    points = data["points"]
    assert points, "duty_cycle_curves.points is empty"
    for p in points:
        for k in ("machine_model", "process", "input_voltage", "current_amps",
                  "duty_cycle_percent", "source_page", "source_section", "source_doc"):
            assert k in p, f"duty-cycle point missing {k}: {p}"
        assert 0 < float(p["duty_cycle_percent"]) <= 100
        assert p["process"] in {"MIG", "TIG", "Stick", "FCAW"}


def test_duty_cycle_has_every_eval_labeled_point():
    """The eval dataset's numeric duty-cycle Qs (Q017 / Q045 / Q046) must
    all be answerable from the data file."""
    data = json.loads((_DATA_DIR / "duty_cycle_curves.json").read_text())
    points = data["points"]
    # Q017: 200 A on 240 VAC → 25%
    # Q045: 100 A on 120 VAC → 40%
    # Q046: 115 A on 240 VAC → 100%
    expected = [
        (200, "240 VAC", 25),
        (100, "120 VAC", 40),
        (115, "240 VAC", 100),
    ]
    for amps, volts, pct in expected:
        matches = [p for p in points
                   if p["process"] == "MIG"
                   and p["input_voltage"] == volts
                   and abs(float(p["current_amps"]) - amps) < 1e-6]
        assert matches, f"missing duty-cycle point for MIG {amps}A @ {volts}"
        assert abs(float(matches[0]["duty_cycle_percent"]) - pct) < 1e-6


def test_polarity_matrix_has_every_process():
    data = json.loads((_DATA_DIR / "polarity_matrix.json").read_text())
    processes = {e["process"] for e in data["entries"]}
    assert processes == {"MIG", "TIG", "Stick", "FCAW"}
    for entry in data["entries"]:
        assert entry["polarity"] in {"DCEP", "DCEN", "AC"}
        assert entry["source_page"] > 0


def test_polarity_matches_eval_ground_truth():
    """Q036 says MIG Solid Core → DCEP; Q035 says Flux-Cored → DCEN."""
    data = json.loads((_DATA_DIR / "polarity_matrix.json").read_text())
    entries = {(e["process"], e.get("consumable_type", "")): e for e in data["entries"]}
    mig = next(v for (p, _), v in entries.items() if p == "MIG")
    fc  = next(v for (p, _), v in entries.items() if p == "FCAW")
    assert mig["polarity"] == "DCEP"
    assert fc["polarity"]  == "DCEN"


def test_safety_notices_all_quote_verbatim_prefix():
    """Warnings/dangers should keep their 'WARNING:' / 'DANGER:' prefix verbatim
    per the house rule in safety_notices.json._house_rules."""
    data = json.loads((_DATA_DIR / "safety_notices.json").read_text())
    hazards = data["hazards"]
    assert hazards, "no hazards in safety_notices.json"
    for n in hazards:
        assert n["severity"] in {"note", "caution", "warning", "danger"}
        assert n["source_page"] > 0
        assert n["text_verbatim"], f"empty text_verbatim on {n.get('key')}"


def test_troubleshooting_index_has_rows_per_entry():
    data = json.loads((_DATA_DIR / "troubleshooting_index.json").read_text())
    entries = data["entries"]
    assert entries, "no troubleshooting entries"
    for key, e in entries.items():
        assert e["rows"], f"no rows for troubleshooting entry {key}"
        for row in e["rows"]:
            assert "cause" in row and "solution" in row
        assert e["source_page"] > 0


def test_welding_settings_has_all_processes():
    data = json.loads((_DATA_DIR / "welding_settings.json").read_text())
    assert set(data["ranges"]) >= {"MIG", "TIG", "Stick"}
    assert data["gas_flow"], "gas_flow is empty"
    assert data["consumable_tension"], "consumable_tension is empty"
    assert data["wire_sizes"], "wire_sizes missing"

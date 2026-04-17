"""
Tests for app.tools.lookup_polarity.
"""

from __future__ import annotations

import pytest

from app.tools._base import INPUT_OUT_OF_RANGE, MISS
from app.tools.lookup_polarity import PolarityInputs, lookup_polarity


@pytest.mark.parametrize("process, consumable, expected_polarity", [
    ("MIG",   "Solid Core",       "DCEP"),   # Q036
    ("FCAW",  None,                "DCEN"),  # Q035
    ("FCAW",  "Flux-Cored",       "DCEN"),
    ("TIG",   None,                "DCEN"),
    ("Stick", None,                "DCEP"),
])
def test_polarity_happy_paths(process, consumable, expected_polarity):
    r = lookup_polarity(PolarityInputs(process=process, consumable_type=consumable))
    assert r.is_hit()
    assert r.payload["polarity"] == expected_polarity
    assert r.provenance.source_pages, "provenance missing source_pages"


def test_mig_solid_core_has_correct_socket_instructions():
    r = lookup_polarity(PolarityInputs(process="MIG", consumable_type="Solid Core"))
    assert r.payload["ground_clamp_socket"] == "negative"
    assert r.payload["electrode_socket"] == "positive"


def test_fcaw_flux_cored_has_flipped_sockets():
    r = lookup_polarity(PolarityInputs(process="FCAW", consumable_type="Flux-Cored"))
    assert r.payload["ground_clamp_socket"] == "positive"
    assert r.payload["electrode_socket"] == "negative"


def test_unknown_process_is_input_error():
    r = lookup_polarity(PolarityInputs(process="laser", consumable_type="whatever"))
    assert r.status == INPUT_OUT_OF_RANGE
    assert r.error.code == "unknown_process"


def test_process_alias_normalisation():
    r = lookup_polarity(PolarityInputs(process="gmaw"))
    assert r.is_hit()
    assert r.payload["process"] == "MIG"

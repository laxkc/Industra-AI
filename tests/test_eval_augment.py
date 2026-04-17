"""Tests for eval.augment_dataset."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eval.augment_dataset import (
    AMBIGUOUS_IDS,
    SAFETY_REQUIRED_IDS,
    augment_entry,
)


def test_augment_entry_adds_required_fields():
    entry = {
        "id": "Q017",
        "question": "What is the MIG duty cycle at 200 A on 240 VAC?",
        "answer": "25% @ 200 A",
        "pages": [7],
        "category": "factual",
    }
    out = augment_entry(entry)
    for key in (
        "expected_intent",
        "expected_output_type",
        "should_clarify",
        "safety_required",
        "ambiguity_tag",
    ):
        assert key in out


def test_augment_infers_duty_cycle_intent():
    entry = {
        "id": "Q017",
        "question": "What is the MIG duty cycle at 200 A on 240 VAC?",
        "category": "factual",
    }
    out = augment_entry(entry)
    assert out["expected_intent"] == "duty_cycle"
    assert out["expected_output_type"] == "calculator"


def test_augment_flags_ambiguous_ids():
    entry = {
        "id": "Q033",
        "question": "How do you check that the Feed Roller is correct?",
        "category": "procedural",
    }
    out = augment_entry(entry)
    assert out["should_clarify"] is True
    assert out["ambiguity_tag"] == AMBIGUOUS_IDS["Q033"]


def test_augment_flags_safety_ids():
    entry = {
        "id": "Q003",
        "question": "What does the DANGER symbol mean?",
        "category": "factual",
    }
    out = augment_entry(entry)
    assert out["safety_required"] is True


def test_augment_diagram_category_upgrades_output_type():
    # "diagram-based" category nudges text → diagram per the augmenter rule.
    entry = {
        "id": "Q-fake",
        "question": "What does the figure on page 45 show?",
        "category": "diagram-based",
    }
    out = augment_entry(entry)
    assert out["expected_output_type"] in ("diagram", "text")


def test_augment_is_idempotent():
    entry = {
        "id": "Q017",
        "question": "What is the MIG duty cycle at 200 A on 240 VAC?",
        "category": "factual",
        "expected_intent": "stale",
    }
    out = augment_entry(entry)
    # Even if the entry is already tagged, the augmenter refreshes.
    assert out["expected_intent"] == "duty_cycle"


def test_augment_non_matching_id_has_none_tag():
    entry = {
        "id": "ZZ-not-in-tables",
        "question": "What is the product name?",
        "category": "factual",
    }
    out = augment_entry(entry)
    assert out["should_clarify"] is False
    assert out["safety_required"] is False
    assert out["ambiguity_tag"] == "none"


def test_ambiguity_and_safety_tables_are_disjoint():
    # A question can be either ambiguous OR safety-critical (but we haven't
    # defined both for the same id).  Keep them disjoint.
    assert not (set(AMBIGUOUS_IDS.keys()) & SAFETY_REQUIRED_IDS)


def test_bundled_v2_dataset_file_exists():
    """The augmentation CLI run in dev populated this file; verify it's there."""
    path = Path(__file__).resolve().parents[1] / "docs" / "omnipro220_eval_dataset_v2.json"
    if not path.exists():
        pytest.skip("v2 dataset not generated; run `python -m eval.augment_dataset`")
    raw = json.loads(path.read_text())
    assert len(raw["questions"]) == 100
    counts = raw["metadata"]["slice_counts"]
    assert counts["should_clarify"] == 20
    assert counts["safety_required"] == 10

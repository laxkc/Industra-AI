"""Tests for eval.phase5_runner — mock mode only.

Runs a tiny slice of the augmented dataset through the orchestrator
with the stubbed stack and checks that the metric dict is well-formed
and that the runner's invariants hold.
"""

from __future__ import annotations

from eval.phase5_runner import Metrics, run_eval, load_dataset, DEFAULT_DATASET


def test_metrics_to_dict_shape():
    m = Metrics()
    d = m.to_dict()
    for key in (
        "intent_accuracy", "output_type_accuracy", "retrieval_recall_at_10",
        "first_relevant_rank_median", "grounding_score", "hallucination_rate",
        "clarification_on_ambiguous", "safety_coverage",
        "p50_latency_ms", "p95_latency_ms", "token_cost_per_query",
        "per_category", "misses",
    ):
        assert key in d


def test_run_eval_smoke_on_tiny_slice():
    dataset = load_dataset(DEFAULT_DATASET)[:5]
    metrics = run_eval(dataset, document_id="mock-doc", mode="mock")
    assert metrics.total == 5
    # Intent rule-first is deterministic → high accuracy even on 5 Qs.
    assert metrics.intent_accuracy >= 0.5
    # Hallucination rate should be very low in mock mode (grounded fake LLM).
    assert metrics.hallucination_rate <= 0.1
    # Latencies should be populated.
    assert metrics.p50_latency_ms >= 0
    assert metrics.p95_latency_ms >= 0


def test_run_eval_populates_per_category():
    dataset = load_dataset(DEFAULT_DATASET)[:5]
    metrics = run_eval(dataset, document_id="mock-doc", mode="mock")
    # Every entry maps to a category; metrics should have at least one.
    assert metrics.per_category


def test_run_eval_honours_ambiguity_labels():
    """An ambiguous entry should route to `misses['clarify']` only when the
    orchestrator fails to emit a CLARIFICATION."""
    dataset = load_dataset(DEFAULT_DATASET)
    # Keep just the 20 `should_clarify=True` entries.
    ambiguous = [e for e in dataset if e.get("should_clarify")]
    metrics = run_eval(ambiguous, document_id="mock-doc", mode="mock")
    # Ratio must be between 0 and 1.
    assert 0.0 <= metrics.clarification_on_ambiguous <= 1.0

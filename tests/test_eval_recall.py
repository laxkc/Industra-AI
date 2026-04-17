"""
Tests for eval.recall — pure Python, uses the bundled eval dataset +
a fake retriever so there's no dependency on the live stack.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from eval.recall import (
    EvalEntry,
    evaluate_retriever,
    first_relevant_rank,
    hit_at_k,
    load_eval_dataset,
)


# ── Fakes ────────────────────────────────────────────────────────────────────

@dataclass
class FakeRes:
    page_number: int


def _fake(pages: list[int]) -> list[FakeRes]:
    return [FakeRes(page_number=p) for p in pages]


# ── hit_at_k ────────────────────────────────────────────────────────────────

def test_hit_at_k_true_when_expected_in_top_k():
    assert hit_at_k([5, 6], _fake([1, 2, 3, 4, 5]), k=5) is True


def test_hit_at_k_false_when_expected_past_k():
    assert hit_at_k([5], _fake([1, 2, 3, 4, 5]), k=3) is False


def test_hit_at_k_empty_expected_is_false():
    assert hit_at_k([], _fake([1, 2, 3]), k=3) is False


def test_hit_at_k_no_results_is_false():
    assert hit_at_k([1], [], k=10) is False


def test_hit_at_k_handles_string_page_numbers():
    # Dataset may have stringified ints; should still work
    @dataclass
    class _R:
        page_number: str
    results = [_R(page_number="5")]
    # Our hit_at_k attempts int() on the attribute
    assert hit_at_k([5], results, k=1) is True


# ── first_relevant_rank ─────────────────────────────────────────────────────

def test_first_relevant_rank_returns_one_based_index():
    assert first_relevant_rank([7], _fake([1, 2, 7, 9])) == 3


def test_first_relevant_rank_returns_none_if_no_hit():
    assert first_relevant_rank([99], _fake([1, 2, 3])) is None


# ── evaluate_retriever ──────────────────────────────────────────────────────

def _entry(id_: str, pages: list[int], cat: str = "factual", mod: str = "text") -> EvalEntry:
    return EvalEntry(
        id=id_, question=f"q for {id_}", answer="a", section="s",
        pages=pages, modality=mod, category=cat,
    )


def test_evaluate_retriever_perfect_recall():
    dataset = [_entry("q1", [1]), _entry("q2", [2])]
    # Oracle retriever returns the expected page first
    def oracle(q): return _fake([int(q.split()[-1][1]) for _ in range(10)])
    report = evaluate_retriever(dataset, oracle, ks=(1, 5, 10))
    assert report.recall_at[1] == 1.0
    assert report.recall_at[5] == 1.0
    assert report.recall_at[10] == 1.0
    assert report.median_first_rank == 1.0


def test_evaluate_retriever_zero_recall():
    dataset = [_entry("q1", [99])]
    def miss(q): return _fake([1, 2, 3])
    report = evaluate_retriever(dataset, miss, ks=(1, 5, 10))
    assert report.recall_at[1] == 0.0
    assert report.recall_at[10] == 0.0
    assert "q1" in report.misses


def test_evaluate_retriever_per_category_breakdown():
    dataset = [
        _entry("q1", [1], cat="factual"),
        _entry("q2", [2], cat="procedural"),
        _entry("q3", [99], cat="procedural"),  # will miss
    ]
    def mostly_ok(q):
        # Return the right page for q1/q2, wrong for q3
        if "q1" in q: return _fake([1])
        if "q2" in q: return _fake([2])
        return _fake([7, 8, 9])
    report = evaluate_retriever(dataset, mostly_ok, ks=(1,))
    assert report.per_category["factual"][1] == 1.0
    assert report.per_category["procedural"][1] == 0.5


def test_evaluate_retriever_empty_dataset():
    report = evaluate_retriever([], lambda q: [], ks=(5,))
    assert report.total == 0
    assert report.recall_at == {}
    assert report.median_first_rank is None


def test_evaluate_retriever_summary_line_format():
    dataset = [_entry("q1", [1])]
    def ok(q): return _fake([1])
    report = evaluate_retriever(dataset, ok, ks=(1, 5))
    line = report.summary_line()
    assert "n=1" in line
    assert "recall@1=1.000" in line
    assert "recall@5=1.000" in line


# ── Bundled dataset sanity checks ────────────────────────────────────────────

def test_bundled_dataset_loads():
    entries = load_eval_dataset()
    assert len(entries) == 100
    assert entries[0].id == "Q001"
    # Every entry has at least one page label (needed for recall scoring)
    no_pages = [e for e in entries if not e.pages]
    assert no_pages == [], f"entries without pages: {[e.id for e in no_pages]}"
    # Categories should be one of the known labels
    cats = {e.category for e in entries}
    assert cats.issubset({"factual", "procedural", "diagram-based"})

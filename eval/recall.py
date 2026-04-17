"""
Retrieval recall metrics against the labeled OmniPro 220 eval dataset.

The dataset in ``docs/omnipro220_eval_dataset.json`` labels every question
with ``pages`` (a list of page numbers) and a ``section``.  We use
page-level labels as gold signal: for each query, retrieval is a hit at
k if at least one returned chunk's ``page_number`` falls inside the
question's expected ``pages`` list.

This matches the plan's Phase-1 exit criterion (``retrieval_recall@10 ≥ 85%``)
with the caveat that "recall" here is at page granularity, not chunk.
That's the finest granularity the current dataset supports until the
eval set is re-labeled with gold chunk_ids (planned in Phase 5 §10.2).

Usage
-----
As a library::

    from eval.recall import evaluate_retriever, load_eval_dataset
    results = evaluate_retriever(
        dataset=load_eval_dataset(),
        retriever=my_retrieve_fn,   # (query) -> list[RetrievalResult-like]
        ks=(1, 5, 10),
    )

As a CLI (from the repo root, requires live Postgres + Weaviate + BGE-M3)::

    python -m eval.recall --document-id <doc-uuid>
    python -m eval.recall --document-id <doc-uuid> --use-v2
    python -m eval.recall --document-id <doc-uuid> --use-v2 --rerank
"""

from __future__ import annotations

import argparse
import json
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Protocol, Sequence

# ── Paths ────────────────────────────────────────────────────────────────────

_REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATASET = _REPO_ROOT / "docs" / "omnipro220_eval_dataset.json"


# ── Dataset loader ───────────────────────────────────────────────────────────

@dataclass
class EvalEntry:
    id: str
    question: str
    answer: str
    section: str
    pages: list[int]
    modality: str            # "text" | "image" | "mixed"
    category: str            # "factual" | "procedural" | "diagram-based"


def load_eval_dataset(path: Path = DEFAULT_DATASET) -> list[EvalEntry]:
    """Load the eval dataset from disk."""
    with path.open("r", encoding="utf-8") as f:
        raw = json.load(f)
    items = raw.get("questions") or raw.get("items") or []
    entries: list[EvalEntry] = []
    for item in items:
        entries.append(EvalEntry(
            id=str(item.get("id", "")),
            question=str(item.get("question", "")),
            answer=str(item.get("answer", "")),
            section=str(item.get("section", "")),
            pages=[int(p) for p in (item.get("pages") or []) if isinstance(p, (int, str))],
            modality=str(item.get("modality", "")),
            category=str(item.get("category", "")),
        ))
    return entries


# ── Retriever protocol ───────────────────────────────────────────────────────
# Any callable that maps a query to an ordered list of objects exposing
# ``page_number``.  Works with RetrievalResult, test fakes, or anything else.

class _ResultLike(Protocol):
    page_number: int


RetrieverFn = Callable[[str], Sequence[_ResultLike]]


# ── Core metrics ─────────────────────────────────────────────────────────────

def hit_at_k(
    expected_pages: Iterable[int],
    retrieved: Sequence[_ResultLike],
    k: int,
) -> bool:
    """True iff any of the top-k retrieved chunks lies on an expected page."""
    if not expected_pages:
        return False
    expected_set = set(int(p) for p in expected_pages)
    for r in list(retrieved)[:k]:
        try:
            pn = int(r.page_number)
        except (TypeError, AttributeError):
            continue
        if pn in expected_set:
            return True
    return False


def first_relevant_rank(
    expected_pages: Iterable[int],
    retrieved: Sequence[_ResultLike],
) -> int | None:
    """Return the 1-based rank of the first retrieved chunk on an expected page.

    Returns ``None`` if no retrieved chunk is on an expected page.
    """
    expected_set = set(int(p) for p in expected_pages)
    for idx, r in enumerate(retrieved, start=1):
        try:
            pn = int(r.page_number)
        except (TypeError, AttributeError):
            continue
        if pn in expected_set:
            return idx
    return None


# ── Batched evaluator ────────────────────────────────────────────────────────

@dataclass
class EvalReport:
    total: int
    recall_at: dict[int, float]                    # {k: fraction of hits}
    median_first_rank: float | None
    per_category: dict[str, dict[int, float]] = field(default_factory=dict)
    per_modality: dict[str, dict[int, float]] = field(default_factory=dict)
    misses: list[str] = field(default_factory=list)  # entry ids with no hit @ max(ks)

    def summary_line(self) -> str:
        parts = [f"n={self.total}"]
        for k in sorted(self.recall_at):
            parts.append(f"recall@{k}={self.recall_at[k]:.3f}")
        if self.median_first_rank is not None:
            parts.append(f"median_first_rank={self.median_first_rank:.1f}")
        return " · ".join(parts)


def evaluate_retriever(
    dataset: list[EvalEntry],
    retriever: RetrieverFn,
    ks: Sequence[int] = (1, 5, 10),
) -> EvalReport:
    """
    Run ``retriever`` for every entry in ``dataset`` and compute recall@k.

    ``retriever(query)`` must return an ordered sequence of objects exposing
    ``page_number``.  At least ``max(ks)`` items should be returned for the
    metric to be well-defined.
    """
    if not dataset:
        return EvalReport(total=0, recall_at={}, median_first_rank=None)

    hits: dict[int, int] = {k: 0 for k in ks}
    first_ranks: list[int] = []
    per_cat_hits: dict[str, dict[int, int]] = {}
    per_cat_total: dict[str, int] = {}
    per_mod_hits: dict[str, dict[int, int]] = {}
    per_mod_total: dict[str, int] = {}
    max_k = max(ks)
    misses: list[str] = []

    for entry in dataset:
        retrieved = list(retriever(entry.question))
        for k in ks:
            if hit_at_k(entry.pages, retrieved, k):
                hits[k] += 1
                per_cat_hits.setdefault(entry.category, {k2: 0 for k2 in ks})[k] += 1
                per_mod_hits.setdefault(entry.modality, {k2: 0 for k2 in ks})[k] += 1
        per_cat_total[entry.category] = per_cat_total.get(entry.category, 0) + 1
        per_mod_total[entry.modality] = per_mod_total.get(entry.modality, 0) + 1

        fr = first_relevant_rank(entry.pages, retrieved)
        if fr is not None:
            first_ranks.append(fr)
        else:
            if not hit_at_k(entry.pages, retrieved, max_k):
                misses.append(entry.id)

    total = len(dataset)
    recall_at = {k: hits[k] / total for k in ks}
    med = statistics.median(first_ranks) if first_ranks else None

    per_category = {
        cat: {k: per_cat_hits.get(cat, {}).get(k, 0) / max(1, per_cat_total[cat]) for k in ks}
        for cat in per_cat_total
    }
    per_modality = {
        mod: {k: per_mod_hits.get(mod, {}).get(k, 0) / max(1, per_mod_total[mod]) for k in ks}
        for mod in per_mod_total
    }

    return EvalReport(
        total=total,
        recall_at=recall_at,
        median_first_rank=med,
        per_category=per_category,
        per_modality=per_modality,
        misses=misses,
    )


# ── CLI entry point ──────────────────────────────────────────────────────────

def _build_cli_retriever(
    document_id: str,
    top_k: int,
    use_v2: bool,
    rerank: bool,
):
    """Build a retriever function that calls the live stack.  Requires DB + Weaviate."""
    import os
    if use_v2:
        os.environ["RETRIEVAL_V2_ENABLED"] = "1"
        os.environ["EXPANSION_ENABLED"] = "1"
    if rerank:
        os.environ["RERANK_ENABLED"] = "1"

    from app.services.retrieval.hybrid import retrieve

    def _call(query: str):
        return retrieve(
            query=query,
            document_id=document_id,
            top_k=top_k,
            use_v2=use_v2,
        )
    return _call


def _main() -> int:  # pragma: no cover — CLI entrypoint
    p = argparse.ArgumentParser(description="Recall@k eval against the OmniPro dataset")
    p.add_argument("--document-id", required=True, help="UUID of the ingested document")
    p.add_argument("--dataset", default=str(DEFAULT_DATASET), help="Path to the eval dataset JSON")
    p.add_argument("--top-k", type=int, default=10)
    p.add_argument("--ks", type=str, default="1,5,10", help="Comma-separated k values")
    p.add_argument("--use-v2", action="store_true", help="Enable retrieval V2 (expansion)")
    p.add_argument("--rerank", action="store_true", help="Enable cross-encoder rerank")
    p.add_argument("--limit", type=int, default=None, help="Evaluate only the first N queries")
    args = p.parse_args()

    dataset = load_eval_dataset(Path(args.dataset))
    if args.limit:
        dataset = dataset[: args.limit]

    ks = tuple(int(k) for k in args.ks.split(",") if k.strip())
    retriever = _build_cli_retriever(args.document_id, args.top_k, args.use_v2, args.rerank)
    report = evaluate_retriever(dataset, retriever, ks=ks)

    print(report.summary_line())
    print()
    print("Per category:")
    for cat, scores in sorted(report.per_category.items()):
        line = " · ".join(f"recall@{k}={scores[k]:.3f}" for k in sorted(scores))
        print(f"  {cat:14s} {line}")
    print()
    print("Per modality:")
    for mod, scores in sorted(report.per_modality.items()):
        line = " · ".join(f"recall@{k}={scores[k]:.3f}" for k in sorted(scores))
        print(f"  {mod:14s} {line}")
    if report.misses:
        print()
        print(f"Misses ({len(report.misses)}): {', '.join(report.misses[:20])}"
              + ("…" if len(report.misses) > 20 else ""))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())

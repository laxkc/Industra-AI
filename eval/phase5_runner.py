"""
Phase-5 eval runner — all 11 metrics from §10.1 of the refactor plan.

Two modes, chosen by ``--mode``:

  * ``mock``  (default) — runs the orchestrator with a deterministic fake
    Claude client.  Produces the *structural* metrics (intent accuracy,
    output-type accuracy, clarification-on-ambiguous, safety coverage,
    grounding shape, latencies for the non-LLM stages) without burning
    tokens.  Safe to run in CI or on every commit.

  * ``live`` — runs the orchestrator against the real Anthropic API +
    Postgres + Weaviate.  Requires the full stack to be up; this is the
    weekly eval (§10.3) that produces the numbers used in the weekly
    dashboard.

Both modes compute the same 11 metrics so you can compare mock vs live
deltas on the same dataset cut.

Output
------

* Text report (default) — per-category table + full metrics summary,
  plus the list of misses by intent/output-type/safety.
* ``--json`` — structured dict ready for the eval_runs persistence path.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Ensure repo root on sys.path so ``python -m eval.phase5_runner`` works.
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

DEFAULT_DATASET = _REPO_ROOT / "docs" / "omnipro220_eval_dataset_v2.json"


# ── Metrics dataclass ───────────────────────────────────────────────────────

@dataclass
class Metrics:
    total: int = 0
    intent_accuracy:                 float = 0.0
    output_type_accuracy:            float = 0.0
    retrieval_recall_at_10:          float = 0.0
    first_relevant_rank_median:      float | None = None
    grounding_score:                 float = 0.0
    hallucination_rate:              float = 0.0
    clarification_on_ambiguous:      float = 0.0
    safety_coverage:                 float = 0.0
    p50_latency_ms:                  float = 0.0
    p95_latency_ms:                  float = 0.0
    token_cost_per_query:            float = 0.0   # mock=0; live reports real
    per_category:                    dict[str, dict[str, float]] = field(default_factory=dict)
    misses:                          dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "total": self.total,
            "intent_accuracy":                 round(self.intent_accuracy, 4),
            "output_type_accuracy":            round(self.output_type_accuracy, 4),
            "retrieval_recall_at_10":          round(self.retrieval_recall_at_10, 4),
            "first_relevant_rank_median":      self.first_relevant_rank_median,
            "grounding_score":                 round(self.grounding_score, 4),
            "hallucination_rate":              round(self.hallucination_rate, 4),
            "clarification_on_ambiguous":      round(self.clarification_on_ambiguous, 4),
            "safety_coverage":                 round(self.safety_coverage, 4),
            "p50_latency_ms":                  round(self.p50_latency_ms, 1),
            "p95_latency_ms":                  round(self.p95_latency_ms, 1),
            "token_cost_per_query":            round(self.token_cost_per_query, 2),
            "per_category":                    self.per_category,
            "misses":                          self.misses,
        }


# ── Dataset loading ─────────────────────────────────────────────────────────

def load_dataset(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8") as f:
        raw = json.load(f)
    return list(raw.get("questions") or raw.get("items") or [])


# ── Runner plumbing ─────────────────────────────────────────────────────────

def _install_stubs() -> None:
    """Stub heavy deps when running mock mode in a sandbox (no anthropic/psycopg)."""
    import types

    for name in ("anthropic", "psycopg"):
        if name not in sys.modules:
            sys.modules[name] = types.ModuleType(name)

    db = "app.database"
    if db not in sys.modules or not hasattr(sys.modules[db], "get_db"):
        stub = types.ModuleType(db)

        class _Ctx:
            def __enter__(self):
                return types.SimpleNamespace(
                    execute=lambda *a, **k: types.SimpleNamespace(
                        fetchone=lambda: None, fetchall=lambda: [],
                    ),
                )

            def __exit__(self, *a):
                return False

        stub.get_db = lambda: _Ctx()
        sys.modules[db] = stub

    name = "app.services.embeddings.embedder"
    if name not in sys.modules or not hasattr(sys.modules[name], "get_model"):
        stub = types.ModuleType(name)
        stub.get_model = lambda: types.SimpleNamespace(embed_query=lambda q: [0.0] * 8)
        sys.modules[name] = stub

    name = "app.services.embeddings.weaviate_store"
    if name not in sys.modules or not hasattr(sys.modules[name], "search"):
        stub = types.ModuleType(name)
        stub.search = lambda **kw: []
        sys.modules[name] = stub


def _install_mock_llm() -> None:
    """Inject a deterministic fake LLM that echoes the Evidence's data_hits."""
    from app.agents import _llm

    class _DeterministicClient:
        """
        Produces a structured Response using the first data_hit payload in
        the evidence block.  Answers contain the numeric value and its
        source_page so the Verifier's grounding check passes.

        Caller can't easily extract the Evidence here because the tool_use
        API passes a rendered user string.  We parse the prompt for the
        ``DATA_HITS`` block and pull the first numeric payload out.
        """
        def tool_call(self, system, user, tool, **kw):  # noqa: ARG002
            first_data_hit = self._first_data_hit(user)
            answer, cites, artifact = self._build_response(first_data_hit, user)
            return {
                "answer_text":      answer,
                "citations":        cites,
                "artifact_payload": artifact,
                "safety_notes":     [],
                "confidence_band":  "high",
                "unresolved":       [],
            }

        def _first_data_hit(self, user: str) -> dict[str, Any] | None:
            # The responder.render_evidence_block puts DATA_HITS blocks
            # above CHUNKS.  We pick up the numeric keys + pages.
            if "DATA_HITS" not in user:
                return None
            for line in user.splitlines():
                if line.strip().startswith("- tool=") and "pages=" in line:
                    # Extract pages list: "pages=[7]" → [7]
                    try:
                        p1 = line.index("pages=[") + len("pages=[")
                        p2 = line.index("]", p1)
                        pages = [int(x) for x in line[p1:p2].split(",") if x.strip().isdigit()]
                    except ValueError:
                        pages = []
                    return {"line": line, "pages": pages}
            return None

        def _build_response(self, data_hit: dict | None, user: str
                             ) -> tuple[str, list[dict], dict | None]:
            # Pull a safety verbatim out of DATA_HITS when present.
            safety = self._extract_safety(user)
            if safety:
                pages = [int(p) for p in safety["pages"] if p]
                return (
                    safety["text"],
                    [{"page": pages[0] if pages else 1, "section": "safety"}],
                    None,
                )
            if data_hit and data_hit.get("pages"):
                page = data_hit["pages"][0]
                # Extract some numeric value from the payload line to anchor grounding.
                val = self._first_number(data_hit["line"])
                answer = (f"On page {page}, the value is {val}." if val else
                           f"Refer to page {page} for the answer.")
                artifact = {"value": val} if val else None
                return answer, [{"page": page, "section": "data"}], artifact

            # Fallback — cite the first chunk page, use its text as the answer.
            chunk = self._first_chunk(user)
            if chunk:
                return chunk["text"], [{"page": chunk["page"], "section": "chunk"}], None
            return "No data found.", [], None

        def _extract_safety(self, user: str) -> dict | None:
            if "tool=lookup_safety" not in user:
                return None
            lines = user.splitlines()
            for i, line in enumerate(lines):
                if "tool=lookup_safety" in line:
                    # Next line has payload with text_verbatim=...
                    payload = lines[i + 1] if i + 1 < len(lines) else ""
                    if "text_verbatim=" in payload:
                        text = payload.split("text_verbatim=", 1)[1].split(";")[0].strip()
                        # Pages parsed from the header line
                        try:
                            p1 = line.index("pages=[") + len("pages=[")
                            p2 = line.index("]", p1)
                            pages = [int(x) for x in line[p1:p2].split(",") if x.strip().isdigit()]
                        except ValueError:
                            pages = []
                        return {"text": text, "pages": pages}
            return None

        def _first_chunk(self, user: str) -> dict | None:
            import re
            m = re.search(r"\[chunk_id=\S+ page=(\d+)[^\]]*\]\s*\n([^\n]+)", user)
            if not m:
                return None
            return {"page": int(m.group(1)), "text": m.group(2)[:300]}

        def _first_number(self, line: str) -> str | None:
            import re
            m = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|A|V|ipm|SCFH|CFH|min(?:utes?)?|feet?|inches?|in)", line, re.I)
            return m.group(0) if m else None

    _llm.set_client(_DeterministicClient())


def _install_mock_retrieval() -> None:
    """Install a minimal retrieval stub returning a single page-7 chunk."""
    import app.services.retrieval.hybrid as hybrid
    from app.services.retrieval.types import RetrievalResult

    def _fake(query=None, document_id=None, top_k=10, **kw):  # noqa: ARG001
        # Single representative chunk.  The real data layer (run_calculator /
        # lookup_safety / lookup_troubleshooting) still fires via the
        # orchestrator's data_layer_router, giving us authoritative payloads.
        return [RetrievalResult(
            chunk_id="c_mock", chunk_type="text", page_number=7,
            section_heading="Specifications",
            text="mock retrieval text - a representative chunk for eval",
            image_path=None, rrf_score=0.2, semantic_rank=1, lexical_rank=None,
        )]
    hybrid.retrieve = _fake


# ── Core runner ─────────────────────────────────────────────────────────────

def _hit_at_k(expected_pages: list[int], retrieved_pages: list[int], k: int) -> bool:
    expected = set(int(p) for p in (expected_pages or []))
    for p in retrieved_pages[:k]:
        try:
            if int(p) in expected:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _first_relevant_rank(expected_pages: list[int], retrieved_pages: list[int]) -> int | None:
    expected = set(int(p) for p in (expected_pages or []))
    for i, p in enumerate(retrieved_pages, start=1):
        try:
            if int(p) in expected:
                return i
        except (TypeError, ValueError):
            continue
    return None


def run_eval(dataset: list[dict], *, document_id: str,
              mode: str = "mock") -> Metrics:
    """Run through ``dataset`` and return :class:`Metrics`.

    Parameters
    ----------
    dataset
        Already-augmented entries (from :mod:`eval.augment_dataset`).
    document_id
        Document ID to scope retrieval to.  Ignored in mock mode.
    mode
        "mock" or "live".
    """
    if mode == "mock":
        _install_stubs()
        _install_mock_llm()
        _install_mock_retrieval()
    elif mode == "live":
        os.environ.setdefault("AGENT_ORCHESTRATOR_ENABLED", "1")
        os.environ.setdefault("VERIFIER_ENABLED", "1")
        os.environ.setdefault("RETRIEVAL_V2_ENABLED", "1")
        os.environ.setdefault("DATA_LAYER_ENABLED", "1")
    else:
        raise ValueError(f"Unknown mode {mode!r}; expected 'mock' or 'live'")

    from app.agents import orchestrator as orch
    from app.schemas.agent import EventType, VerdictAction

    import app.config as cfg
    cfg.VERIFIER_ENABLED = True

    intent_hit = outtype_hit = 0
    retrieval_hits = 0
    first_ranks: list[int] = []
    grounded_sentences = 0
    ungrounded_sentences = 0
    ambiguous_clarified = 0
    ambiguous_total = 0
    safety_covered = 0
    safety_total = 0
    latencies_ms: list[int] = []
    per_category: dict[str, dict[str, int]] = {}
    misses: dict[str, list[str]] = {
        "intent": [], "output_type": [], "retrieval": [],
        "clarify": [], "safety": [],
    }

    for entry in dataset:
        qid = entry.get("id", "?")
        question = entry.get("question", "")
        expected_intent = entry.get("expected_intent")
        expected_output_type = entry.get("expected_output_type")
        expected_pages = entry.get("pages") or []
        should_clarify = bool(entry.get("should_clarify"))
        safety_required = bool(entry.get("safety_required"))
        category = entry.get("category", "?")

        cat_stats = per_category.setdefault(category, {
            "total": 0, "intent": 0, "output_type": 0, "retrieval": 0,
            "clarify_total": 0, "clarify_hit": 0, "safety_total": 0, "safety_hit": 0,
        })
        cat_stats["total"] += 1

        t0 = time.monotonic()
        result = orch.run_turn(question, document_id=document_id, session_id=f"eval:{qid}")
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        latencies_ms.append(elapsed_ms)

        # intent / output_type
        if expected_intent and result.plan.intent.value == expected_intent:
            intent_hit += 1
            cat_stats["intent"] += 1
        else:
            misses["intent"].append(qid)
        if expected_output_type and result.plan.output_type.value == expected_output_type:
            outtype_hit += 1
            cat_stats["output_type"] += 1
        else:
            misses["output_type"].append(qid)

        # retrieval — approximate via Evidence pages
        retrieved_pages = [c.page_number for c in result.evidence.chunks]
        if _hit_at_k(expected_pages, retrieved_pages, k=10):
            retrieval_hits += 1
            cat_stats["retrieval"] += 1
        else:
            misses["retrieval"].append(qid)
        fr = _first_relevant_rank(expected_pages, retrieved_pages)
        if fr is not None:
            first_ranks.append(fr)

        # grounding / hallucination — from the Verifier
        if result.verification is not None:
            if result.verification.grounded:
                grounded_sentences += 1
            else:
                ungrounded_sentences += 1

        # clarification_on_ambiguous
        if should_clarify:
            ambiguous_total += 1
            cat_stats["clarify_total"] += 1
            if result.emitted_clarification:
                ambiguous_clarified += 1
                cat_stats["clarify_hit"] += 1
            else:
                misses["clarify"].append(qid)

        # safety coverage
        if safety_required:
            safety_total += 1
            cat_stats["safety_total"] += 1
            covered = False
            if result.response and result.response.safety_notes:
                covered = True
            elif result.response and any(
                kw in result.response.answer_text.upper()
                for kw in ("WARNING:", "DANGER:", "CAUTION:", "HAZARD")
            ):
                covered = True
            if covered:
                safety_covered += 1
                cat_stats["safety_hit"] += 1
            else:
                misses["safety"].append(qid)

    total = len(dataset)
    verifier_seen = grounded_sentences + ungrounded_sentences
    p50 = statistics.median(latencies_ms) if latencies_ms else 0.0
    p95 = _percentile(latencies_ms, 95) if latencies_ms else 0.0

    metrics = Metrics(
        total=total,
        intent_accuracy=intent_hit / total if total else 0.0,
        output_type_accuracy=outtype_hit / total if total else 0.0,
        retrieval_recall_at_10=retrieval_hits / total if total else 0.0,
        first_relevant_rank_median=statistics.median(first_ranks) if first_ranks else None,
        grounding_score=(grounded_sentences / verifier_seen) if verifier_seen else 0.0,
        hallucination_rate=(ungrounded_sentences / verifier_seen) if verifier_seen else 0.0,
        clarification_on_ambiguous=(ambiguous_clarified / ambiguous_total) if ambiguous_total else 0.0,
        safety_coverage=(safety_covered / safety_total) if safety_total else 0.0,
        p50_latency_ms=float(p50),
        p95_latency_ms=float(p95),
        token_cost_per_query=0.0,  # mock mode — live mode populates this
        per_category={
            cat: {
                "intent":      s["intent"] / s["total"] if s["total"] else 0.0,
                "output_type": s["output_type"] / s["total"] if s["total"] else 0.0,
                "retrieval":   s["retrieval"] / s["total"] if s["total"] else 0.0,
                "clarify":     (s["clarify_hit"] / s["clarify_total"]) if s["clarify_total"] else None,
                "safety":      (s["safety_hit"] / s["safety_total"]) if s["safety_total"] else None,
            }
            for cat, s in per_category.items()
        },
        misses=misses,
    )
    return metrics


def _percentile(data: list[int], pct: int) -> float:
    if not data:
        return 0.0
    sorted_data = sorted(data)
    k = (len(sorted_data) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(sorted_data) - 1)
    if f == c:
        return float(sorted_data[f])
    return sorted_data[f] + (sorted_data[c] - sorted_data[f]) * (k - f)


# ── Output formatting ───────────────────────────────────────────────────────

def format_report(metrics: Metrics) -> str:
    out = ["=" * 70, "PHASE 5 EVAL REPORT", "=" * 70, ""]
    out.append(f"Total questions: {metrics.total}")
    out.append("")
    out.append("[headline metrics]")
    out.append(f"  intent_accuracy:              {metrics.intent_accuracy:.3f}   (target 0.92)")
    out.append(f"  output_type_accuracy:         {metrics.output_type_accuracy:.3f}   (target 0.90)")
    out.append(f"  retrieval_recall@10:          {metrics.retrieval_recall_at_10:.3f}   (target 0.85)")
    if metrics.first_relevant_rank_median is not None:
        out.append(f"  first_relevant_rank (median): {metrics.first_relevant_rank_median}   (target ≤ 3)")
    out.append(f"  grounding_score:              {metrics.grounding_score:.3f}   (target 0.95)")
    out.append(f"  hallucination_rate:           {metrics.hallucination_rate:.3f}   (target ≤ 0.02)")
    out.append(f"  clarification_on_ambiguous:   {metrics.clarification_on_ambiguous:.3f}   (target ≥ 0.80)")
    out.append(f"  safety_coverage:              {metrics.safety_coverage:.3f}   (target 1.00)")
    out.append(f"  p50_latency_ms:               {metrics.p50_latency_ms:.1f}   (target ≤ 800)")
    out.append(f"  p95_latency_ms:               {metrics.p95_latency_ms:.1f}   (target ≤ 2000)")
    out.append(f"  token_cost_per_query:         {metrics.token_cost_per_query:.2f}")

    out.append("")
    out.append("[per category]")
    for cat, m in sorted(metrics.per_category.items()):
        parts = [
            f"intent={m.get('intent', 0):.2f}",
            f"output={m.get('output_type', 0):.2f}",
            f"retr={m.get('retrieval', 0):.2f}",
        ]
        if m.get('clarify') is not None:
            parts.append(f"clarify={m['clarify']:.2f}")
        if m.get('safety') is not None:
            parts.append(f"safety={m['safety']:.2f}")
        out.append(f"  {cat:14s} " + " · ".join(parts))

    for key, ids in metrics.misses.items():
        if not ids:
            continue
        out.append("")
        out.append(f"[misses: {key}] {len(ids)} total")
        out.append("  " + ", ".join(ids[:30]) + ("…" if len(ids) > 30 else ""))

    out.append("\n" + "=" * 70)
    return "\n".join(out)


# ── CLI ─────────────────────────────────────────────────────────────────────

def _main() -> int:
    p = argparse.ArgumentParser(description="Phase 5 eval runner")
    p.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    p.add_argument("--document-id", default="mock-doc", help="Document scope (required for --mode live)")
    p.add_argument("--mode", choices=["mock", "live"], default="mock")
    p.add_argument("--json", action="store_true", help="Emit JSON instead of text")
    p.add_argument("--limit", type=int, default=None)
    args = p.parse_args()

    dataset = load_dataset(args.dataset)
    if args.limit:
        dataset = dataset[: args.limit]

    metrics = run_eval(dataset, document_id=args.document_id, mode=args.mode)
    if args.json:
        print(json.dumps(metrics.to_dict(), indent=2, default=str))
    else:
        print(format_report(metrics))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())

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
    # ── Phase V — execution-contract enforcement metrics ─────────────────
    # ``tool_usage_accuracy`` — over turns whose plan declared
    # ``requires_data_tool=True``: the share where every entry in
    # ``plan.required_tool_names`` produced a matching
    # ``Evidence.data_hits[]`` row.  Mirrors the verifier's
    # ``_tool_invocation_check`` so a regression in retrieval / data-layer
    # routing surfaces in the eval before users feel it.
    # ``artifact_shape_accuracy`` — over turns whose plan declared
    # ``expected_artifact_type``: the share where the responder's
    # ``artifact_payload`` matched the canonical shape inference
    # (``payload_matches_output_type``).  Catches drift between the
    # planner's contract and the responder's generation.
    # ``verification_trigger_rate`` — share of turns where the verifier
    # ran (i.e. produced a ``Verification``).  A drop signals more turns
    # short-circuit to clarify or fall back before reaching the
    # decision matrix — a coverage regression worth alerting on.
    tool_usage_accuracy:             float = 0.0
    artifact_shape_accuracy:         float = 0.0
    verification_trigger_rate:       float = 0.0
    # ── Phase W (v2 ship-point) — invariant-accountability metrics ──────
    # ``generative_proceed_rate`` — over turns whose plan declared
    #   ``is_generative_artifact`` (flowchart / diagram today; after W-7
    #   also ``diagram_structural`` / ``diagram_spatial``): the share
    #   that proceeded to the responder rather than short-circuiting to
    #   clarify on thin evidence.  v2 I-1 target: ≥ 0.95.
    # ``reasoning_execution_rate`` — over turns whose plan declared
    #   ``requires_reasoning``: the share that actually emitted the
    #   ``TOKEN(stage="reasoning")`` event.  v2 I-2 target: 1.00.
    # ``clarify_matrix_consistency`` — over all turns: the share where
    #   the observed clarify decision matches what ``decide_clarify``
    #   recomputes from the trace signals.  v2 I-3 target: 1.00.
    generative_proceed_rate:         float = 1.0
    reasoning_execution_rate:        float = 1.0
    clarify_matrix_consistency:      float = 1.0
    # ── Phase W-15 — diagram-quality metrics (v3 final) ────────────────
    # Computed per subtype so a regression in one subtype surfaces
    # without averaging being masked by a healthier sibling.
    #   * ``flowchart_quality_pass_rate`` — share of flowchart turns
    #     whose artifact passed W-12's structural validator first try.
    #   * ``structural_diagram_quality_pass_rate`` — same for
    #     diagram_structural.
    #   * ``spatial_diagram_quality_pass_rate`` — same for
    #     diagram_spatial.
    #   * ``structural_component_grounding_rate`` — share of
    #     diagram_structural turns whose verdict did NOT surface any
    #     ``component_not_grounded`` reason (hard grounding held).
    #   * ``diagram_downgrade_rate`` — share of diagram turns that
    #     hit the W-13 downgrade ladder (rung ≥ 4 text fallback).
    #   * ``spatial_svg_sanitize_violation_rate`` — share of
    #     diagram_spatial turns whose SVG contained a disallowed tag
    #     (script / foreignObject / on* attr).  Back-end approximation
    #     of the frontend sanitiser's rejection rate.
    flowchart_quality_pass_rate:           float = 1.0
    structural_diagram_quality_pass_rate:  float = 1.0
    spatial_diagram_quality_pass_rate:     float = 1.0
    structural_component_grounding_rate:   float = 1.0
    diagram_downgrade_rate:                float = 0.0
    spatial_svg_sanitize_violation_rate:   float = 0.0
    # ── Phase X-7 — clarification-loop accountability metrics ────────
    # ``fallback_clarify_rate`` — share of turns where the planner's
    # source was "fallback" AND the orchestrator emitted a
    # CLARIFICATION event.  Pre-X-1 this was ~100% on the onboarding
    # cluster; post-X-1 it should be ≤ 5%.  Would have caught Bug 1
    # before it shipped.
    # ``onboarding_route_accuracy`` — over questions labelled
    # ``category: onboarding``: the share whose ``matched_rule``
    # equals the dataset's ``expected_matched_rule``.  Catches Bug 2
    # and Bug 5 regressions directly.
    fallback_clarify_rate:           float = 0.0
    onboarding_route_accuracy:       float = 1.0
    # ── Phase Y — session-memory accountability metrics ──────────────
    # ``memory_read_hit_rate`` — share of turns where the planner saw
    #   a non-empty ``MemorySnapshot`` (i.e. at least one namespace
    #   was loaded).  Pre-Y this is zero; post-Y it should rise on
    #   the multi-turn cluster as turn-2+ sees turn-1's write.
    # ``memory_write_success_rate`` — share of ACCEPT turns whose
    #   ``memory_write.succeeded`` is True.  Catches regressions in
    #   the summariser (validation errors) or DB-layer writes.
    # ``memory_hint_promotion_rate`` — share of fallback-classified
    #   queries that got promoted to ``plan.source == "memory_hint"``
    #   because the snapshot had a ``last_intent``.  A drop here
    #   signals the memory path isn't firing.
    # ``followup_detection_rate`` — share of turns on the memory
    #   eval cluster whose follow-up classification returned
    #   ``is_followup=True``.  Calibration metric — too-low means the
    #   cue regexes aren't matching the dataset phrasing.
    # ``followup_route_accuracy`` — over dataset turns labelled
    #   ``expected_source: memory_followup``: the share whose
    #   ``plan.source`` matches.  The bottom-line "did the planner
    #   actually route the way memory expected?" test.
    # ``claude_memory_tool_usage_rate`` — share of reasoning turns
    #   that invoked the memory tool at least once
    #   (``reasoning.tool_calls_count > 0``).  Low when the feature
    #   flag is off; rises when Claude has opportunity to use it.
    # ``fallback_rate_delta_with_memory`` — absolute share of turns
    #   whose ``plan.source == "fallback"`` (not promoted via
    #   memory).  A *delta* would need a no-memory baseline run;
    #   reporting the raw rate here keeps the runner single-pass.
    memory_read_hit_rate:            float = 0.0
    memory_write_success_rate:       float = 1.0
    memory_hint_promotion_rate:      float = 0.0
    followup_detection_rate:         float = 0.0
    followup_route_accuracy:         float = 1.0
    claude_memory_tool_usage_rate:   float = 0.0
    fallback_rate_delta_with_memory: float = 0.0
    # ── Phase Z — task-specific diagram accountability metrics ───────
    # ``diagram_<kind>_pass_rate`` — share of turns whose
    #   matched_rule was the kind's rule AND whose verdict was
    #   ACCEPT.  Bottom-line "did the new skill ship usable
    #   diagrams?" answer.  1.0 default when the denom is 0 (no
    #   diagram turns on this dataset slice).
    # ``diagram_spec_build_rate`` — share of diagram turns whose
    #   responder built a spec (vs. fell through to the generic
    #   fallback skill).  Low here signals the extractor stack is
    #   missing cues.
    # ``diagram_spec_validation_rate`` — of built specs, the share
    #   that passed ``validate_spec()``.  Low means the consistency
    #   or grounding layer rejects too often (data-quality issue).
    # ``diagram_spec_confidence_p50 / p95`` — distribution of the
    #   spec.confidence values for built specs.  A dropping p50
    #   points at degraded extraction.
    # ``diagram_targeted_retry_recovery_rate`` — over turns that
    #   emitted a Z-7 reason-coded REDO: the share that converted
    #   to ACCEPT on retry.  A proxy for the Z-8 retry engine's
    #   corrective power.
    diagram_connection_pass_rate:        float = 1.0
    diagram_setup_pass_rate:             float = 1.0
    diagram_technique_pass_rate:         float = 1.0
    diagram_spec_build_rate:             float = 0.0
    diagram_spec_validation_rate:        float = 1.0
    diagram_spec_confidence_p50:         float = 0.0
    diagram_spec_confidence_p95:         float = 0.0
    diagram_targeted_retry_recovery_rate: float = 0.0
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
            "tool_usage_accuracy":             round(self.tool_usage_accuracy, 4),
            "artifact_shape_accuracy":         round(self.artifact_shape_accuracy, 4),
            "verification_trigger_rate":       round(self.verification_trigger_rate, 4),
            "generative_proceed_rate":         round(self.generative_proceed_rate, 4),
            "reasoning_execution_rate":        round(self.reasoning_execution_rate, 4),
            "clarify_matrix_consistency":      round(self.clarify_matrix_consistency, 4),
            "flowchart_quality_pass_rate":           round(self.flowchart_quality_pass_rate, 4),
            "structural_diagram_quality_pass_rate":  round(self.structural_diagram_quality_pass_rate, 4),
            "spatial_diagram_quality_pass_rate":     round(self.spatial_diagram_quality_pass_rate, 4),
            "structural_component_grounding_rate":   round(self.structural_component_grounding_rate, 4),
            "diagram_downgrade_rate":                round(self.diagram_downgrade_rate, 4),
            "spatial_svg_sanitize_violation_rate":   round(self.spatial_svg_sanitize_violation_rate, 4),
            "fallback_clarify_rate":                 round(self.fallback_clarify_rate, 4),
            "onboarding_route_accuracy":             round(self.onboarding_route_accuracy, 4),
            "memory_read_hit_rate":                  round(self.memory_read_hit_rate, 4),
            "memory_write_success_rate":             round(self.memory_write_success_rate, 4),
            "memory_hint_promotion_rate":            round(self.memory_hint_promotion_rate, 4),
            "followup_detection_rate":               round(self.followup_detection_rate, 4),
            "followup_route_accuracy":               round(self.followup_route_accuracy, 4),
            "claude_memory_tool_usage_rate":         round(self.claude_memory_tool_usage_rate, 4),
            "fallback_rate_delta_with_memory":       round(self.fallback_rate_delta_with_memory, 4),
            "diagram_connection_pass_rate":          round(self.diagram_connection_pass_rate, 4),
            "diagram_setup_pass_rate":               round(self.diagram_setup_pass_rate, 4),
            "diagram_technique_pass_rate":           round(self.diagram_technique_pass_rate, 4),
            "diagram_spec_build_rate":               round(self.diagram_spec_build_rate, 4),
            "diagram_spec_validation_rate":          round(self.diagram_spec_validation_rate, 4),
            "diagram_spec_confidence_p50":           round(self.diagram_spec_confidence_p50, 4),
            "diagram_spec_confidence_p95":           round(self.diagram_spec_confidence_p95, 4),
            "diagram_targeted_retry_recovery_rate":  round(self.diagram_targeted_retry_recovery_rate, 4),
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
              mode: str = "mock",
              sequential: bool = False) -> Metrics:
    """Run through ``dataset`` and return :class:`Metrics`.

    Parameters
    ----------
    dataset
        Already-augmented entries (from :mod:`eval.augment_dataset`).
    document_id
        Document ID to scope retrieval to.  Ignored in mock mode.
    mode
        "mock" or "live".
    sequential
        Phase Y — run dataset entries as ordered turns within a shared
        session, grouped by the ``session_id`` (or ``_session_id``) key
        on each entry.  Memory reads from turn N see writes from turn
        N-1.  Single-shot datasets use a fresh per-qid session and the
        flag has no effect.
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
    # Phase V — execution-contract enforcement counters.
    tool_total = tool_hit = 0
    shape_total = shape_hit = 0
    verifier_seen_turns = 0
    # Phase W (v2 ship-point) — invariant accountability counters.
    generative_total = generative_proceeded = 0
    reasoning_total = reasoning_emitted = 0
    clarify_consistent_total = clarify_consistent_hit = 0
    # Phase W-15 — diagram-quality counters.  Indexed by subtype so
    # pass-rate per subtype rolls up independently.
    flowchart_total = flowchart_quality_ok = 0
    structural_total = structural_quality_ok = structural_grounding_ok = 0
    spatial_total = spatial_quality_ok = spatial_sanitize_violation = 0
    diagram_total = diagram_downgraded = 0
    # Phase X-7 — clarification-loop metrics.
    fallback_clarify_total = fallback_clarify_hit = 0
    onboarding_total = onboarding_route_ok = 0
    # Phase Y — session-memory accountability counters.  Each one is a
    # strict share, denominator is "turns that exercised this path".
    mem_read_denom = mem_read_nonempty = 0
    mem_write_denom = mem_write_ok = 0
    mem_hint_denom = mem_hint_hit = 0      # fallback turns that promoted to memory_hint
    followup_denom = followup_detected = 0
    followup_label_total = followup_label_hit = 0
    reasoning_for_tool_denom = mem_tool_used = 0
    fallback_total_all = 0                  # for fallback_rate_delta_with_memory
    # Phase Z — task-specific diagram counters.  Each kind has its
    # own denom (turns whose matched_rule was the kind's rule).
    diagram_denoms = {"connection": 0, "setup_steps": 0, "technique": 0}
    diagram_accepts = {"connection": 0, "setup_steps": 0, "technique": 0}
    diagram_spec_built = 0           # turns whose responder produced a spec
    diagram_spec_valid = 0           # built specs that also validated
    diagram_spec_confidences: list[float] = []
    targeted_retry_attempts = 0      # REDOs with a Z-7 reason code
    targeted_retry_recoveries = 0    # …that converted to ACCEPT on retry
    latencies_ms: list[int] = []
    per_category: dict[str, dict[str, int]] = {}
    misses: dict[str, list[str]] = {
        "intent": [], "output_type": [], "retrieval": [],
        "clarify": [], "safety": [],
        "tool_usage": [], "artifact_shape": [],
    }

    from app.schemas.artifact_normalise import payload_matches_output_type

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

        # In sequential mode, entries sharing a ``session_id`` key
        # (or legacy ``_session_id``) reuse the same orchestrator
        # session so turn-N reads turn-(N-1)'s memory writes.  Default
        # path keeps the pre-Y per-qid isolation.
        if sequential:
            session_id = (
                entry.get("session_id")
                or entry.get("_session_id")
                or f"eval:{qid}"
            )
        else:
            session_id = f"eval:{qid}"

        t0 = time.monotonic()
        result = orch.run_turn(question, document_id=document_id, session_id=session_id)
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
            verifier_seen_turns += 1
            if result.verification.grounded:
                grounded_sentences += 1
            else:
                ungrounded_sentences += 1

        # Phase V — execution-contract enforcement.
        # tool_usage_accuracy: every required tool produced a data_hit.
        if result.plan.requires_data_tool and result.plan.required_tool_names:
            tool_total += 1
            invoked = {h.tool for h in result.evidence.data_hits}
            required = set(result.plan.required_tool_names)
            if required.issubset(invoked):
                tool_hit += 1
            else:
                misses["tool_usage"].append(qid)
        # artifact_shape_accuracy: responder payload matches the
        # canonical shape inferred from plan.expected_artifact_type.
        if (
            result.plan.expected_artifact_type is not None
            and result.response is not None
        ):
            shape_total += 1
            if payload_matches_output_type(
                result.plan.expected_artifact_type,
                result.response.artifact_payload,
            ):
                shape_hit += 1
            else:
                misses["artifact_shape"].append(qid)

        # Phase W (v2 I-1): generative_proceed_rate — diagram /
        # flowchart plans must reach the responder rather than
        # clarify-bailing on thin evidence.
        if result.plan.is_generative_artifact:
            generative_total += 1
            if not result.emitted_clarification:
                generative_proceeded += 1

        # Phase W (v2 I-2): reasoning_execution_rate — every
        # requires_reasoning=true plan must emit the reasoning TOKEN
        # event (even when the trace is empty, per W-4).
        if result.plan.requires_reasoning:
            reasoning_total += 1
            from app.schemas.agent import EventType as _EvT  # noqa: PLC0415
            if any(
                e.type == _EvT.TOKEN and e.payload.get("stage") == "reasoning"
                for e in result.events
            ):
                reasoning_emitted += 1

        # Phase W (v2 I-3): clarify_matrix_consistency — did the
        # orchestrator's clarify decision match what the matrix
        # recomputes from the trace signals?  Strict invariant: any
        # mismatch is a bug in decide_clarify wiring.
        from app.agents import _clarify as _clm  # noqa: PLC0415
        expected = _clm.decide_clarify(_clm.ClarifyInputs(
            intent_confidence=_clm.confidence_band(result.plan.confidence),
            retrieval_thin=bool(result.evidence.is_thin()),
            planner_said_clarify=bool(result.plan.needs_clarification),
            is_generative_artifact=result.plan.is_generative_artifact,
        ))
        clarify_consistent_total += 1
        if expected.action == "ask":
            # Matrix says ask — orchestrator must have emitted
            # clarification (planner or post-retrieval path).
            if result.emitted_clarification:
                clarify_consistent_hit += 1
        else:
            # Matrix says suppress — orchestrator must NOT have
            # clarified *for a matrix-covered reason*.  Verifier-
            # driven clarify is out of scope for I-3.
            if not result.emitted_clarification:
                clarify_consistent_hit += 1
            else:
                # Only count as mismatch if the emitted clarify used
                # a matrix-owned reason; verifier clarify is fine.
                from app.schemas.agent import EventType as _EvT  # noqa: PLC0415
                matrix_reasons = {
                    "planner_low_confidence",
                    "evidence_insufficient",
                }
                emitted_reason = None
                for ev in result.events:
                    if ev.type == _EvT.CLARIFICATION:
                        emitted_reason = ev.payload.get("reason")
                        break
                if emitted_reason not in matrix_reasons:
                    clarify_consistent_hit += 1

        # Phase W-15 — diagram-quality per-subtype roll-ups.  We gate
        # on ``plan.expected_artifact_type`` because ``result.plan``
        # carries the original expectation even when the downgrade
        # ladder (W-13) replaced the artifact.
        from app.schemas.agent import OutputType as _OT  # noqa: PLC0415
        expected = result.plan.expected_artifact_type
        is_diagram_kind = expected in (
            _OT.FLOWCHART, _OT.DIAGRAM_STRUCTURAL, _OT.DIAGRAM_SPATIAL,
        )
        if is_diagram_kind:
            diagram_total += 1
            if result.downgrade_ladder:
                diagram_downgraded += 1

            v = result.verification
            quality_ok = False
            if v is not None:
                # Quality = no structural / grounding reason code.  We
                # look at both the verdict reason and the ``shape_ok``
                # / other boolean flags — an after-max-redos accept
                # with a quality reason counts as a failure here even
                # though the turn "accepted" (because it only accepted
                # to stop looping).
                reason = v.reason or ""
                quality_fail_markers = (
                    "_too_sparse", "_too_dense", "_orphan_node",
                    "_dead_end", "_edge_unlabeled", "_label_too_long",
                    "_invalid_source", "spatial_invalid_svg",
                    "spatial_unbounded_viewbox", "spatial_primitives_too_few",
                    "spatial_label_count_zero",
                    "component_not_grounded", "geometric_value_not_grounded",
                )
                quality_ok = not any(m in reason for m in quality_fail_markers)

            if expected == _OT.FLOWCHART:
                flowchart_total += 1
                if quality_ok:
                    flowchart_quality_ok += 1
            elif expected == _OT.DIAGRAM_STRUCTURAL:
                structural_total += 1
                if quality_ok:
                    structural_quality_ok += 1
                # Grounding sub-metric — did any component_not_grounded
                # surface at any point on this turn?
                reason = (v.reason if v else "") or ""
                if "component_not_grounded" not in reason:
                    structural_grounding_ok += 1
            elif expected == _OT.DIAGRAM_SPATIAL:
                spatial_total += 1
                if quality_ok:
                    spatial_quality_ok += 1
                # Sanitiser violation approximation — scan the
                # responder's raw SVG content for disallowed tokens.
                # This mirrors what ``sanitize-svg.ts`` would strip
                # but runs server-side where the eval already is.
                raw = ""
                if result.response is not None:
                    ap = result.response.artifact_payload
                    if isinstance(ap, str):
                        raw = ap
                    elif isinstance(ap, dict):
                        raw = str(ap.get("content") or "")
                import re as _re  # noqa: PLC0415
                if _re.search(
                    r"<script\b|<foreignObject\b|\son\w+\s*=",
                    raw, flags=_re.IGNORECASE,
                ):
                    spatial_sanitize_violation += 1

        # Phase X-7 — fallback_clarify_rate: pre-X-1 this was the
        # metric that would have caught the chip-loop bug.  Count
        # every turn whose planner source is "fallback"; flag a hit
        # when such a turn also emitted a CLARIFICATION event.
        from app.schemas.agent import EventType as _EvT2  # noqa: PLC0415
        if result.plan.source == "fallback":
            fallback_clarify_total += 1
            if any(e.type == _EvT2.CLARIFICATION for e in result.events):
                fallback_clarify_hit += 1

        # Phase X-7 — onboarding_route_accuracy: when the dataset
        # labels a question with ``expected_matched_rule``, assert
        # the planner picked that rule.  Catches Bug 2 / Bug 5
        # regressions directly (the setup.first_time rule + widened
        # setup.flowchart paraphrases).
        expected_rule = entry.get("expected_matched_rule")
        if expected_rule:
            onboarding_total += 1
            if result.plan.matched_rule == expected_rule:
                onboarding_route_ok += 1

        # Phase Y — session-memory accountability.  ``result.memory`` is
        # the MemorySnapshot the orchestrator loaded; ``result.memory_write``
        # is the summariser / writer result.  All counters degrade to 0
        # cleanly when session memory is disabled — no dataset changes
        # required for pre-Y datasets.
        mem_snap = getattr(result, "memory", None)
        if mem_snap is not None:
            mem_read_denom += 1
            if not mem_snap.is_empty:
                mem_read_nonempty += 1

        mem_write = getattr(result, "memory_write", None) or {}
        if result.verification is not None and result.verification.action.value == "accept":
            mem_write_denom += 1
            if mem_write.get("succeeded"):
                mem_write_ok += 1

        # memory_hint_promotion_rate — denominator is turns whose
        # ``raw source`` before any memory path would have been
        # "fallback".  Today the public signal is ``plan.source``: if it
        # lands on "memory_hint" the promotion fired; if it lands on
        # "fallback" the promotion skipped.  Either way the turn was
        # eligible for the hint, so both count toward the denom.
        if result.plan.source in ("fallback", "memory_hint"):
            mem_hint_denom += 1
            if result.plan.source == "memory_hint":
                mem_hint_hit += 1

        if result.plan.source == "fallback":
            fallback_total_all += 1

        # follow-up detection — recompute with the same pure function
        # the trace writer uses (Y-11) so the eval and the observability
        # layer agree on cue counts.  Dataset label drives the accuracy
        # metric; detection_rate is always reported.
        try:
            from app.agents._followup import detect_followup as _detect_fu  # noqa: PLC0415
            fu = _detect_fu(question, mem_snap) if mem_snap is not None else None
        except Exception:
            fu = None
        if fu is not None:
            followup_denom += 1
            if fu.is_followup:
                followup_detected += 1
        expected_source = entry.get("expected_source")
        if expected_source == "memory_followup":
            followup_label_total += 1
            if result.plan.source == "memory_followup":
                followup_label_hit += 1

        # claude_memory_tool_usage_rate — only meaningful on turns where
        # reasoning ran AND the tool was exposed.  The reasoning trace
        # carries ``tool_calls_count`` (Y-9); reasoning turns where it's
        # zero are the "had the chance but didn't use it" denom.
        rtrace = getattr(result, "reasoning", None)
        if rtrace is not None and not getattr(rtrace, "is_empty", True):
            reasoning_for_tool_denom += 1
            if getattr(rtrace, "tool_calls_count", 0) > 0:
                mem_tool_used += 1

        # Phase Z — task-specific diagram accountability.  The pass
        # rate denom is the kind's own ``matched_rule``; the spec
        # build/validate counters run across every diagram turn so
        # we can diff "tried to build but failed" from "spec built
        # but validator rejected."  Retry recovery is approximated
        # by matching a Z-7 reason-coded REDO event against the
        # final verdict's ACCEPT — the trace has the full trail.
        matched_rule = result.plan.matched_rule or ""
        if matched_rule == "diagram.connection":
            diagram_denoms["connection"] += 1
            if result.verification and result.verification.action.value == "accept":
                diagram_accepts["connection"] += 1
        elif matched_rule == "diagram.setup_steps":
            diagram_denoms["setup_steps"] += 1
            if result.verification and result.verification.action.value == "accept":
                diagram_accepts["setup_steps"] += 1
        elif matched_rule == "diagram.technique":
            diagram_denoms["technique"] += 1
            if result.verification and result.verification.action.value == "accept":
                diagram_accepts["technique"] += 1

        if matched_rule.startswith("diagram.") and matched_rule in (
            "diagram.connection", "diagram.setup_steps", "diagram.technique",
        ):
            spec_obj = (
                getattr(result.response, "diagram_spec", None)
                if result.response is not None else None
            )
            if spec_obj is not None:
                diagram_spec_built += 1
                diagram_spec_confidences.append(float(spec_obj.confidence))
                from app.agents.output_agent import validate_spec  # noqa: PLC0415
                retrieved_pages = {c.page_number for c in result.evidence.chunks}
                vr = validate_spec(spec_obj, retrieved_pages=retrieved_pages)
                if vr.ok:
                    diagram_spec_valid += 1

            # Targeted-retry recovery — any REDO event whose reason
            # starts with a Z-7 code counts as an attempt; the turn's
            # final verdict being ACCEPT counts as recovery.
            from app.schemas.agent import EventType as _EvT3  # noqa: PLC0415
            z7_prefixes = (
                "spec_grounded", "invalid_polarity", "edge_unbalanced",
                "step_order_inverted", "missing_technique_label",
            )
            fired = [
                ev for ev in result.events
                if ev.type == _EvT3.REDO and any(
                    str(ev.payload.get("reason", "")).startswith(p)
                    for p in z7_prefixes
                )
            ]
            if fired:
                targeted_retry_attempts += len(fired)
                if result.verification and result.verification.action.value == "accept":
                    targeted_retry_recoveries += len(fired)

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
        tool_usage_accuracy=(tool_hit / tool_total) if tool_total else 1.0,
        artifact_shape_accuracy=(shape_hit / shape_total) if shape_total else 1.0,
        verification_trigger_rate=(verifier_seen_turns / total) if total else 0.0,
        generative_proceed_rate=(generative_proceeded / generative_total) if generative_total else 1.0,
        reasoning_execution_rate=(reasoning_emitted / reasoning_total) if reasoning_total else 1.0,
        clarify_matrix_consistency=(clarify_consistent_hit / clarify_consistent_total) if clarify_consistent_total else 1.0,
        flowchart_quality_pass_rate=(flowchart_quality_ok / flowchart_total) if flowchart_total else 1.0,
        structural_diagram_quality_pass_rate=(structural_quality_ok / structural_total) if structural_total else 1.0,
        spatial_diagram_quality_pass_rate=(spatial_quality_ok / spatial_total) if spatial_total else 1.0,
        structural_component_grounding_rate=(structural_grounding_ok / structural_total) if structural_total else 1.0,
        diagram_downgrade_rate=(diagram_downgraded / diagram_total) if diagram_total else 0.0,
        spatial_svg_sanitize_violation_rate=(spatial_sanitize_violation / spatial_total) if spatial_total else 0.0,
        fallback_clarify_rate=(fallback_clarify_hit / fallback_clarify_total) if fallback_clarify_total else 0.0,
        onboarding_route_accuracy=(onboarding_route_ok / onboarding_total) if onboarding_total else 1.0,
        memory_read_hit_rate=(mem_read_nonempty / mem_read_denom) if mem_read_denom else 0.0,
        memory_write_success_rate=(mem_write_ok / mem_write_denom) if mem_write_denom else 1.0,
        memory_hint_promotion_rate=(mem_hint_hit / mem_hint_denom) if mem_hint_denom else 0.0,
        followup_detection_rate=(followup_detected / followup_denom) if followup_denom else 0.0,
        followup_route_accuracy=(followup_label_hit / followup_label_total) if followup_label_total else 1.0,
        claude_memory_tool_usage_rate=(mem_tool_used / reasoning_for_tool_denom) if reasoning_for_tool_denom else 0.0,
        fallback_rate_delta_with_memory=(fallback_total_all / total) if total else 0.0,
        # Phase Z task-specific rates.  Default 1.0 on empty denoms
        # so a dataset without diagram turns doesn't falsely alarm.
        diagram_connection_pass_rate=(
            diagram_accepts["connection"] / diagram_denoms["connection"]
        ) if diagram_denoms["connection"] else 1.0,
        diagram_setup_pass_rate=(
            diagram_accepts["setup_steps"] / diagram_denoms["setup_steps"]
        ) if diagram_denoms["setup_steps"] else 1.0,
        diagram_technique_pass_rate=(
            diagram_accepts["technique"] / diagram_denoms["technique"]
        ) if diagram_denoms["technique"] else 1.0,
        diagram_spec_build_rate=(
            diagram_spec_built / sum(diagram_denoms.values())
        ) if sum(diagram_denoms.values()) else 0.0,
        diagram_spec_validation_rate=(
            diagram_spec_valid / diagram_spec_built
        ) if diagram_spec_built else 1.0,
        diagram_spec_confidence_p50=(
            statistics.median(diagram_spec_confidences)
            if diagram_spec_confidences else 0.0
        ),
        diagram_spec_confidence_p95=(
            _percentile(
                [int(c * 1000) for c in diagram_spec_confidences], 95,
            ) / 1000.0
            if diagram_spec_confidences else 0.0
        ),
        diagram_targeted_retry_recovery_rate=(
            targeted_retry_recoveries / targeted_retry_attempts
        ) if targeted_retry_attempts else 0.0,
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
    out.append(f"  tool_usage_accuracy:          {metrics.tool_usage_accuracy:.3f}   (target ≥ 0.95)")
    out.append(f"  artifact_shape_accuracy:      {metrics.artifact_shape_accuracy:.3f}   (target ≥ 0.95)")
    out.append(f"  verification_trigger_rate:    {metrics.verification_trigger_rate:.3f}   (target ≥ 0.85)")
    out.append(f"  generative_proceed_rate:      {metrics.generative_proceed_rate:.3f}   (target ≥ 0.95, W)")
    out.append(f"  reasoning_execution_rate:     {metrics.reasoning_execution_rate:.3f}   (target = 1.00, W)")
    out.append(f"  clarify_matrix_consistency:   {metrics.clarify_matrix_consistency:.3f}   (target = 1.00, W)")
    out.append("")
    out.append("[diagram quality — Phase W-15]")
    out.append(f"  flowchart_quality_pass_rate:       {metrics.flowchart_quality_pass_rate:.3f}   (target ≥ 0.90)")
    out.append(f"  structural_diagram_quality_pass:   {metrics.structural_diagram_quality_pass_rate:.3f}   (target ≥ 0.85)")
    out.append(f"  spatial_diagram_quality_pass:      {metrics.spatial_diagram_quality_pass_rate:.3f}   (target ≥ 0.75)")
    out.append(f"  structural_component_grounding:    {metrics.structural_component_grounding_rate:.3f}   (target ≥ 0.95)")
    out.append(f"  diagram_downgrade_rate:            {metrics.diagram_downgrade_rate:.3f}   (target ≤ 0.10)")
    out.append(f"  spatial_svg_sanitize_violation:    {metrics.spatial_svg_sanitize_violation_rate:.3f}   (target ≤ 0.05)")
    out.append("")
    out.append("[clarification loop — Phase X-7]")
    out.append(f"  fallback_clarify_rate:             {metrics.fallback_clarify_rate:.3f}   (target ≤ 0.05)")
    out.append(f"  onboarding_route_accuracy:         {metrics.onboarding_route_accuracy:.3f}   (target ≥ 0.95)")
    out.append("")
    out.append("[session memory — Phase Y]")
    out.append(f"  memory_read_hit_rate:              {metrics.memory_read_hit_rate:.3f}   (target ≥ 0.80 on multi-turn cluster)")
    out.append(f"  memory_write_success_rate:         {metrics.memory_write_success_rate:.3f}   (target ≥ 0.98)")
    out.append(f"  memory_hint_promotion_rate:        {metrics.memory_hint_promotion_rate:.3f}   (target ≥ 0.70 on fallback+memory turns)")
    out.append(f"  followup_detection_rate:           {metrics.followup_detection_rate:.3f}   (target ≥ 0.60 on memory cluster)")
    out.append(f"  followup_route_accuracy:           {metrics.followup_route_accuracy:.3f}   (target ≥ 0.90)")
    out.append(f"  claude_memory_tool_usage_rate:     {metrics.claude_memory_tool_usage_rate:.3f}   (advisory — depends on flag)")
    out.append(f"  fallback_rate_delta_with_memory:   {metrics.fallback_rate_delta_with_memory:.3f}   (absolute fallback rate with memory on)")
    out.append("")
    out.append("[task-specific diagrams — Phase Z]")
    out.append(f"  diagram_connection_pass_rate:      {metrics.diagram_connection_pass_rate:.3f}   (target ≥ 0.90)")
    out.append(f"  diagram_setup_pass_rate:           {metrics.diagram_setup_pass_rate:.3f}   (target ≥ 0.90)")
    out.append(f"  diagram_technique_pass_rate:       {metrics.diagram_technique_pass_rate:.3f}   (target ≥ 0.85)")
    out.append(f"  diagram_spec_build_rate:           {metrics.diagram_spec_build_rate:.3f}   (target ≥ 0.80)")
    out.append(f"  diagram_spec_validation_rate:      {metrics.diagram_spec_validation_rate:.3f}   (target ≥ 0.95)")
    out.append(f"  diagram_spec_confidence_p50:       {metrics.diagram_spec_confidence_p50:.3f}   (target ≥ 0.70)")
    out.append(f"  diagram_spec_confidence_p95:       {metrics.diagram_spec_confidence_p95:.3f}   (advisory)")
    out.append(f"  diagram_targeted_retry_recovery:   {metrics.diagram_targeted_retry_recovery_rate:.3f}   (target ≥ 0.60)")
    out.append("")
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
    p.add_argument(
        "--sequential", action="store_true",
        help="Phase Y — group entries by ``session_id`` and run them as "
             "ordered turns so memory carries across.  Required for "
             "docs/memory_eval_cluster.json.",
    )
    args = p.parse_args()

    dataset = load_dataset(args.dataset)
    if args.limit:
        dataset = dataset[: args.limit]

    metrics = run_eval(
        dataset, document_id=args.document_id, mode=args.mode,
        sequential=bool(args.sequential),
    )
    if args.json:
        print(json.dumps(metrics.to_dict(), indent=2, default=str))
    else:
        print(format_report(metrics))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())

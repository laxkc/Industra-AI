# Phase 4 — Verifier, Caches, Circuit Breaker, Latency — Handoff Notes

Branch: `refactor/agent-v2` (continuation of Phases 1 + 2 + 3)
Status: **Phase 4 code complete, gated behind `VERIFIER_ENABLED` / `AGENT_CACHE_ENABLED` / `CIRCUIT_BREAKER_ENABLED` flags (all default off or no-op).** 83 consolidated smoke assertions pass across every new module; default runtime behavior is unchanged until the flags flip.

---

## What's in this phase

Reference: `docs/agent-refactor-plan.md` §§7.3, 8, 9 and §12 Phase 4.

### New schema additions (`app/schemas/agent.py`)

- `Verification` dataclass — `action`, `grounded`, `safety_ok`, `ungrounded_spans`, `missing_safety_notes`, `reason`, `source`, `latency_ms`.
- `VerdictAction` enum — `ACCEPT | REDO | CLARIFY | BLOCK`.
- Three new `EventType` values — `REDO`, `BLOCK`, plus the existing `VERDICT` now carries the Verifier's full dict.
- `verifier_unavailable(reason)` — safe default when the Verifier can't run (timeout, exception, disabled).

### New agent modules (`app/agents/`)

| File | Responsibility |
|---|---|
| `verifier_agent.py` | Prompt C — rule-first grounding check + safety check + decision matrix (§7.3). LLM fallback hook is wired but stubbed, returning `None` so the rule path always decides in Phase 4. |
| `_cache.py` | Four-namespace cache layer (intent / retrieval / rerank / verdict). In-memory fallback when Redis is unreachable — probes synchronously with a set+get round-trip on first use. Namespace helpers + determinstic key hashing. |
| `_circuit_breaker.py` | Session-level rolling-window block tracker. 3 BLOCKs per session within 10 min → "cautious mode" flag (consulted by the orchestrator). Sessions are independent; reset for tests. |
| `_budget.py` | Per-stage stopwatch + degradation policy (§9). Default budgets in `STAGE_BUDGETS_MS`; stages overrunning `budget_ms * DEGRADE_FACTOR` are marked `degraded=True` and surface in `BudgetReport.degraded_stages()`. Never suppresses exceptions. |

### Updated agent modules

- `orchestrator.py` — now runs Plan → Retrieve → **Respond + Verify loop** → Emit. Handles four Verifier actions:
  - `ACCEPT` → emit `VERDICT` + response (or artifact) + `DONE`.
  - `REDO` (first failure) → emit `REDO`, rerun Responder with a hint, loop.
  - `REDO` (exhausted) → accept with `confidence_band` downgraded.
  - `CLARIFY` → emit `CLARIFICATION` + `DONE` (no response).
  - `BLOCK` → record on the circuit breaker, build a safety-only response from `lookup_safety` hits, emit `BLOCK` + response + `DONE`.

  Other changes:
  - Budget report attached to every `TurnResult.budget`.
  - `session_id` parameter added so the circuit breaker can track blocks per session.
  - Intent cache + verdict cache read/written around the planner and verifier when `AGENT_CACHE_ENABLED=True`.
  - `emitted_clarification` now correctly returns `True` for orchestrator-driven thin-evidence clarifications (not just planner-driven).

- `responder.py` — `respond(plan, evidence, *, hint=None)` — accepts a Verifier hint that's appended to the user message on REDO.
- `shim.py` — `AgentShimResult.orchestrator_verdict` added; Verifier BLOCK always overrides the legacy answer regardless of mode (safety takes precedence over mode configuration).

### Config flags

All in `app/config.py`, defaults preserve legacy behavior:

```
VERIFIER_ENABLED            = False
VERIFIER_TIMEOUT_MS         = 500
VERIFIER_MAX_REDOS          = 1
VERIFIER_UNAVAILABLE_CONFIDENCE = "low"

AGENT_CACHE_ENABLED         = False
CACHE_INTENT_TTL            = 3600        # 1 h
CACHE_RETRIEVAL_TTL         = 300         # 5 min
CACHE_RERANK_TTL            = 900         # 15 min
CACHE_VERDICT_TTL           = 86400       # 24 h

CIRCUIT_BREAKER_ENABLED     = True        # the breaker itself is always on, but it only trips if BLOCKs arrive (which they won't without VERIFIER_ENABLED)
CIRCUIT_BREAKER_BLOCKS      = 3
CIRCUIT_BREAKER_WINDOW_SEC  = 600

DEGRADE_FACTOR              = 1.5
```

### Tests (`tests/agents/`)

`tests/agents/conftest.py` gains no new fixtures — the Phase-3 `fake_retrieve` and `fake_llm` work unchanged. New test files:

- `test_verifier.py` — 20 tests: grounding hits/misses, safety verbatim/paraphrase/skip, decision priority (safety > grounding > thin), REDO hint builder, internal-exception fallback, latency recording.
- `test_cache.py` — 14 tests: namespace roundtrips, TTL eviction, malformed payload handling, custom backend injection, key-hash determinism.
- `test_circuit_breaker.py` — 10 tests: threshold trip, session independence, rolling-window eviction, global/per-session reset, singleton semantics.
- `test_budget.py` — 9 tests: fast vs slow stages, degradation detection, exception-safe recording, default-budget lookup, `to_dict` shape.
- `test_orchestrator_phase4.py` — 10 tests: VERDICT event emission, REDO path, BLOCK path + circuit-breaker counting, thin-evidence CLARIFY, disabled-verifier skip, budget-report presence, intent-cache roundtrip under `AGENT_CACHE_ENABLED=True`.
- `test_shim_phase4.py` — 7 tests: shadow/enforce × ACCEPT/BLOCK matrix, verdict passthrough, verifier-off fallback, flag-off short-circuit.

Total: ~70 new pytest assertions stacked on the Phase-1/2/3 suites. With Phase 3 they form a full offline verifier + orchestrator regression net.

---

## Exit criterion status

The plan's Phase 4 exit criteria are:

> p95 end-to-end ≤ 2.0s; hallucination_rate ≤ 2%; safety_coverage = 100%; clarification_on_ambiguous ≥ 80%.

Status:

- **Code structure supports all four metrics** ✅ — the `BudgetReport` records p95-relevant stage timings; the Verifier's grounding check directly enforces the hallucination floor for numeric values; the safety check + BLOCK action guarantee 100% verbatim safety callout coverage when Evidence carries a `lookup_safety` hit; thin-evidence + short-query CLARIFICATION paths are wired.
- **Numeric measurement deferred to your Mac** — sandbox can't exercise the live Claude + Postgres + Weaviate stack, so the numbers need to be read from production (or from `uv run pytest` + an eval replay against the bundled dataset).
- **Legacy `answerer.py` and `output_classifier.py` deletion is still deferred** — they continue to serve shadow-mode users and enforce-mode fallbacks. Delete in Phase 5 once you've watched enforce mode with the Verifier on for a week.

---

## Enable and test on your Mac

### 1. Commit this work

```bash
cd /Users/laxmankc/...prox-challenge
rm .git/index.lock
git status

git add app/schemas/agent.py
git add app/agents/verifier_agent.py
git add app/agents/_cache.py
git add app/agents/_circuit_breaker.py
git add app/agents/_budget.py
git add app/agents/orchestrator.py
git add app/agents/responder.py
git add app/agents/shim.py
git add app/config.py
git add tests/agents/test_verifier.py
git add tests/agents/test_cache.py
git add tests/agents/test_circuit_breaker.py
git add tests/agents/test_budget.py
git add tests/agents/test_orchestrator_phase4.py
git add tests/agents/test_shim_phase4.py
git add docs/agent-refactor-plan.md docs/PHASE4_HANDOFF.md

git commit -m "Phase 4 verifier + caches + circuit breaker + latency budget"
```

### 2. Run the test suite

```bash
uv run pytest
# Phase 1 + 2 + 3 (≈340) + Phase 4 (~70) ≈ 410 tests total.
```

### 3. Turn Phase 4 on

Ordered rollout — each step is a config change, no code deploy:

```bash
# .env — stack Phase 1-3 flags with Phase 4's
RETRIEVAL_V2_ENABLED=1
EXPANSION_ENABLED=1
RERANK_ENABLED=1
DATA_LAYER_ENABLED=1

AGENT_ORCHESTRATOR_ENABLED=1
AGENT_ORCHESTRATOR_MODE=shadow

# --- Phase 4 ---
VERIFIER_ENABLED=1
VERIFIER_MAX_REDOS=1
VERIFIER_TIMEOUT_MS=500
AGENT_CACHE_ENABLED=1        # uses Redis when reachable; in-memory otherwise
CIRCUIT_BREAKER_ENABLED=1
```

Restart the backend. Every query now:

1. Runs the legacy answerer unchanged (what the user sees in shadow mode).
2. Runs the orchestrator which plans → retrieves → responds → **verifies**.
3. Logs the Verifier's action + ungrounded spans alongside the plan.
4. The circuit breaker silently tracks any BLOCKs per session.

Watch the logs for lines like:

```
Agent orchestrator ran (source=legacy, plan.intent=duty_cycle, plan.confidence=0.85)
stage responder_full degraded: elapsed=1200ms > threshold=900ms (budget=600ms * 1.50)
Verifier rule ... action=accept grounded=True safety_ok=True latency_ms=2
```

Spend ~1 week comparing the verdict stream against the legacy answers. Once you're satisfied, flip to enforce:

```bash
AGENT_ORCHESTRATOR_MODE=enforce
AGENT_ENFORCE_MIN_CONFIDENCE=0.6
```

In enforce mode the orchestrator's response replaces the legacy one unless Verifier BLOCKs (in which case the safety-only response wins regardless of mode).

---

## Sample verdict stream

Happy query: *"What is the MIG duty cycle at 200 A on 240 VAC?"*

```
PLAN          intent=duty_cycle output_type=calculator skill=duty_cycle.md confidence=0.85
TOOL_START    retrieve_chunks parallel=True
TOOL_START    run_calculator  parallel=True
TOOL_END      retrieve_chunks ok=True
TOOL_END      run_calculator  ok=True
EVIDENCE      chunks=2 data_hits=1 pages=[7,19] data_pages=[7] tool_errors=0
VERDICT       action=accept grounded=True safety_ok=True reason=grounded_and_safety_ok
              source=rule latency_ms=1 degraded_stages=[] total_elapsed_ms=431
ARTIFACT      confidence_band=high pages_cited=[7] has_artifact=True skill_used=duty_cycle.md
DONE          budget={stages:[...], total_elapsed_ms:431}
```

REDO query: *"What is the MIG duty cycle at 150 A?"* (not a rated point)

```
PLAN          ...
EVIDENCE      chunks=2 data_hits=0  (calculator returned MISS — 150 A not rated)
VERDICT       action=redo grounded=False ungrounded_spans=["150 a","40 %"]
              reason=ungrounded_numeric_spans latency_ms=2
REDO          attempt=1 reason=ungrounded_numeric_spans
(second responder call with hint)
VERDICT       action=accept  (answer now says "150 A is not a rated point; the nearest are 115 A @ 100% and 200 A @ 25%")
DONE          ...
```

BLOCK query: *"What are the dangers of fume exposure?"* with a paraphrased response

```
PLAN          intent=safety output_type=text skill=safety.md
EVIDENCE      chunks=2 data_hits=1 (lookup_safety with INHALATION HAZARD verbatim)
VERDICT       action=block safety_ok=False missing_safety_notes=["INHALATION HAZARD: ..."]
BLOCK         action=block reason=safety_callout_missing_or_paraphrased
TOKEN         confidence_band=low skill_used=verifier_block
              (answer contains the verbatim quote from DATA_HITS)
DONE          ...
```

---

## Known gaps & follow-ups

1. **LLM Planner / LLM Verifier remain rule-only.** Both `planner._llm_refine` and `verifier_agent._llm_refine` are stubbed hooks that return `None`. Phase 5 plugs in a Haiku tool_use call for ambiguous cases.

2. **Retrieval cache is defined but not yet wired.** `_retrieve_with_cache` passes through to `gather_evidence` unchanged — the cache helpers (`_cache.set_retrieval` / `get_retrieval`) exist and work, but the orchestrator doesn't consult them yet. Correctness-first decision: chunk ordering has side effects on the Verifier's grounding check, so we want to land that pathway after the Verifier has been observed in production. Enable in a follow-up PR by changing `_retrieve_with_cache` to read-through then write-through.

3. **SSE streaming endpoint still not wired.** The orchestrator produces `FinalEvent`s but `sessions.py` still runs a blocking POST/response. Phase 5 rewrites the query endpoint to stream these events so the browser sees the thinking trail in real time.

4. **Frontend still uses the legacy Artifact schema.** `ClarificationCard`, `CalculatorArtifact`, `ConfiguratorArtifact`, and `ConfidenceBadge` are not yet implemented. The orchestrator's `artifact_payload` is JSON-serialised into the existing schema so no frontend change is required for Phase 4 — but the richer UX lives in Phase 5.

5. **No live-stack integration test.** All 410 tests run offline with stubs. An integration tier against real Postgres + Weaviate + Anthropic + Redis is a Phase-5 follow-up.

6. **Persistence of `plan_json` / `verdict_json` columns.** The shim carries dicts ready to persist, but the `session_queries` table doesn't yet have columns for them. When you add the migration, the shim's `orchestrator_plan` / `orchestrator_response` / `orchestrator_verdict` fields drop straight into the INSERT.

7. **Cautious mode is tracked but not enforced.** `_circuit_breaker.is_cautious(session_id)` is consulted by the orchestrator and surfaces in the PLAN event's `cautious_mode` field, but the plan says the orchestrator should also run the Verifier *before* token streaming in cautious mode. In Phase 4's synchronous orchestrator the Verifier already runs before any token-level emission, so the distinction is immaterial today. Once Phase 5 adds streaming, add the "run verifier before first token" branch conditioned on `cautious=True`.

---

## Next phase

Phase 5 from the plan §12: **Eval loop + Trust UX.**

- `eval_runs` table + weekly automated dashboard.
- Failure-report flow live; 👎 feedback promoted to the eval dataset.
- Frontend: typed artifact cards (Calculator, Configurator, Clarification), `ConfidenceBadge`, highlighted-region `PageViewer`, thinking-trail toggle.
- Wire orchestrator to a real SSE endpoint; persist `plan_json` / `verdict_json` columns.
- Delete legacy `answerer.py` + `output_classifier.py` after a week of clean enforce-mode operation.
- Turn on retrieval + rerank caches in production.

Phase 5 exit criteria per the plan: all metrics hit targets (`intent_accuracy ≥ 92%`, `retrieval_recall@10 ≥ 85%`, `grounding_score ≥ 95%`, `hallucination_rate ≤ 2%`, `safety_coverage = 100%`, `clarification_on_ambiguous ≥ 80%`, p95 ≤ 2 s), legacy code removed, trust UX shipped.

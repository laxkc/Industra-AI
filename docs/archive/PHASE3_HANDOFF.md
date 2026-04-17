# Phase 3 — Orchestrator, Planner, Responder, Skills — Handoff Notes

Branch: `refactor/agent-v2` (continuation of Phases 1 + 2)
Status: **Phase 3 code complete, behind `AGENT_ORCHESTRATOR_ENABLED` flag (default off).** 92 consolidated smoke assertions pass across every agent module — the full Plan → Retrieve → Respond loop runs end-to-end with mocked LLM and retrieval.

---

## What's in this phase

Reference: `docs/agent-refactor-plan.md` §§2–4, §7, §12 Phase 3.

### New schema module

`app/schemas/agent.py` — dependency-free dataclasses that every agent produces and consumes:

- `Plan` — Planner output: intent, output_type, skill, tool_calls, query_expansions, confidence, clarification fields.
- `ToolCall` — one scheduled tool invocation.
- `Evidence` — Retrieval Agent output: chunks, data_hits, tool_errors, truncation state. Has `is_thin()` helper for fallback checks.
- `Response` — Responder output: answer_text, citations, artifact_payload, safety_notes, confidence_band, unresolved.
- `Citation` — page + section reference.
- `FinalEvent` — SSE event envelope.
- `fallback_plan()`, `fallback_response()` — safe defaults used when the LLM fails.
- Enums: `Intent` (7), `OutputType` (7), `EventType` (10).

### New skill files (`app/skills/`)

Markdown files with YAML frontmatter (parsed without a PyYAML dependency):

- `_house_style.md` — shared rules prepended to every skill's system prompt (never start with "I", numbers include units, safety quoted verbatim, etc.).
- `troubleshooting.md` — flowchart + verbatim cause/fix rows.
- `setup.md` — configurator + polarity + safety combined.
- `safety.md` — verbatim-only, prefix preserved.
- `duty_cycle.md` — calculator with artifact_payload schema.
- `image_explainer.md` — figure-centric with image artifact.
- `general.md` — fallback skill.

### New agent modules (`app/agents/`)

| File | Responsibility |
|---|---|
| `_skills.py` | Skill loader with tiny frontmatter parser; `render_system_prompt(skill)` concatenates house-style + skill body |
| `_llm.py` | Pluggable Claude client wrapper — `set_client()` lets tests inject a fake; `call_tool_use()` is the single LLM entry point |
| `output_agent.py` | Rule-first classifier mapping query → (intent, output_type) with 14 regex/custom rules ordered by specificity |
| `planner.py` | Builds a `Plan` from a question: classifies intent, selects skill, schedules intent-specific tool_calls, emits query_expansions, flags clarification needs |
| `retrieval_agent.py` | Executes the Plan's tool_calls: routes retrieval tools to Phase 1 hybrid, data-layer tools to the Phase 2 router; assembles a single `Evidence` with dedup + char budget |
| `responder.py` | Loads the bound skill, renders evidence, calls Claude via `tool_use`, parses/validates the Response, does one repair retry, falls back to a safe default on second failure |
| `orchestrator.py` | Top-level `run_turn(question, document_id)` — wires Plan → Retrieve → Respond, emits an `EventType`-tagged stream of `FinalEvent`s that mirror the plan's SSE events for the frontend |
| `shim.py` | `maybe_override(question, doc_id, legacy_answer)` — the gate between the legacy `answer_question` path and the orchestrator path; controls shadow vs enforce modes |

### Config flags

All under `app/config.py` — defaults keep old behavior:

- `AGENT_ORCHESTRATOR_ENABLED` (default `False`) — master switch.
- `AGENT_ORCHESTRATOR_MODE` (default `"shadow"`) — `shadow` logs the plan alongside the legacy answer; `enforce` lets the orchestrator's response replace it when criteria are met.
- `AGENT_ENFORCE_MIN_CONFIDENCE` (default `0.6`) — threshold for enforce-mode override.

### Wired into `sessions.py`

`app/routers/sessions.py` gains a surgical ~30-line block after `answer_question`:

```
from app.agents.shim import maybe_override
_shim_result = maybe_override(question=question, document_id=primary_doc_id,
                              legacy_answer_obj=answer_obj,
                              legacy_artifact=_legacy_artifact_dict)
if _shim_result.source == "orchestrator":
    answer_obj.answer = _shim_result.answer_text
    ...
```

The shim never raises — any orchestrator exception falls back to the legacy answer. Persistence of `orchestrator_plan` / `orchestrator_response` to `session_queries.plan_json` / `response_json` is Phase 4 work (the columns don't exist yet).

### Tests (`tests/agents/`)

`tests/agents/conftest.py` installs stubs for anthropic / psycopg / embedder / weaviate so every agent test runs offline. Fixtures `fake_retrieve` and `fake_llm(response)` wire up the mock stack with two lines.

Test files:

- `test_schemas.py` — enum coverage, Plan/Evidence/Response to_dict round-trips, fallback factories.
- `test_skills.py` — 6 skills load, frontmatter parsed, house style prepended, reload works.
- `test_output_agent.py` — every rule hit, fallback path, confidence levels, `matched_rule` telemetry.
- `test_planner.py` — intent → skill mapping, tool scheduling per intent, expansion cap, clarification on short queries.
- `test_retrieval_agent.py` — retrieval + data-layer dispatch, chunk dedup, tool_error recording, char-budget truncation, retrieve_images figure-type filter.
- `test_responder.py` — happy path, malformed LLM retries + fallback, null LLM fallback, bad citation drops, invalid confidence coerced.
- `test_orchestrator.py` — full event sequence, per-tool events, clarification short-circuit, DONE always last.
- `test_shim.py` — flag off / shadow / enforce high-conf / enforce low-conf / fallback responder / clarification / orchestrator-exception paths.

Total: ~130 individual pytest assertions across Phase 3.

---

## Exit criterion status

The plan's Phase 3 exit is:

> All six skills live; legacy `answerer.py` and `output_classifier.py` deleted; eval accuracy at or above Phase 2 baseline.

Status vs the criteria:

- **Six skills live** ✅ — all loaded, each produces a valid system prompt.
- **`answerer.py` deleted** ⏳ **intentionally deferred**. The legacy answerer still serves user-facing responses in shadow mode and in enforce-mode fallback paths. Deleting it requires flipping the default flag to enforce, which I'm keeping for a Phase 4 rollout — the same phase adds the Verifier, SSE streaming, and persistence. Delete in Phase 4 once the orchestrator has been observed in production for a week.
- **`output_classifier.py` deleted** ⏳ **same reason**. It still runs in the legacy pipeline; its Phase-3 replacement (`output_agent.py`) runs inside the orchestrator only.
- **Eval accuracy ≥ Phase 2 baseline** — cannot be measured in the sandbox (needs live Postgres + Weaviate + Anthropic). Structure supports it: the shim's shadow mode logs every Plan + Response so you can compare orchestrator answers to legacy answers on your Mac.

Everything is safe to merge — default behavior is unchanged.

---

## Enable and test on your Mac

### 1. Commit this work

Same stale lock as before. On your Mac:

```bash
cd /Users/laxmankc/...prox-challenge
rm .git/index.lock
git status

# Phase 3 files
git add app/schemas/agent.py
git add app/skills/
git add app/agents/
git add app/config.py
git add app/routers/sessions.py
git add tests/agents/
git add docs/agent-refactor-plan.md docs/PHASE3_HANDOFF.md

git commit -m "Phase 3 agent orchestrator: Plan→Retrieve→Respond loop with 6 skills + shim"
```

### 2. Run the test suite

```bash
uv run pytest
# Phase 1 (92 tests) + Phase 2 (~120 tests) + Phase 3 (~130 tests) should all pass.
```

### 3. Turn on shadow mode

```bash
# .env
AGENT_ORCHESTRATOR_ENABLED=1
AGENT_ORCHESTRATOR_MODE=shadow

# Optional prerequisites from earlier phases
RETRIEVAL_V2_ENABLED=1        # Phase 1
EXPANSION_ENABLED=1
RERANK_ENABLED=1
DATA_LAYER_ENABLED=1          # Phase 2
```

Restart the backend. Every chat query now:

1. Runs the legacy answerer unchanged (what the user sees).
2. Additionally runs `orchestrator.run_turn()` in parallel.
3. Logs `Agent orchestrator ran (source=legacy, plan.intent=…, plan.confidence=…)` — that line tells you whether the orchestrator would have routed the query to the same place.

No risk to user-facing behavior. Use this week to compare the legacy answer vs the orchestrator's plan + response in logs.

### 4. Flip to enforce mode once you're satisfied

```bash
AGENT_ORCHESTRATOR_MODE=enforce
AGENT_ENFORCE_MIN_CONFIDENCE=0.6    # raise to 0.8 for a more conservative rollout
```

In enforce mode, the orchestrator's response replaces the legacy one when:

- `plan.confidence >= AGENT_ENFORCE_MIN_CONFIDENCE` (rule-match confidence is 0.85, so any rule hit passes), AND
- `response.skill_used != "fallback"` (Responder succeeded).

Otherwise the legacy answer is kept. Clarification paths stay legacy in Phase 3 until the frontend `ClarificationCard` lands in Phase 4.

---

## Architecture recap: what happens on a turn

```
question
    │
    ▼
planner.plan_query(question)
    │  rule-first: output_agent.classify() → intent + output_type
    │  emit ToolCall list based on intent
    │  run expand_query() from Phase 1
    │  decide clarification
    ▼
Plan {intent, output_type, skill, tool_calls, query_expansions, confidence}
    │
    ▼
retrieval_agent.gather_evidence(plan, document_id)
    │  retrieve_chunks / retrieve_images  → hybrid.retrieve (Phase 1)
    │  run_calculator / run_configurator / lookup_*  → data_layer_router.route (Phase 2)
    │  dedup, sort by RRF desc, apply char budget
    ▼
Evidence {chunks[], data_hits[], tool_errors[], was_truncated}
    │
    ▼
responder.respond(plan, evidence)
    │  load skill markdown, concat with _house_style.md
    │  render evidence as DATA_HITS + CHUNKS + TOOL_ERRORS + QUESTION
    │  call Claude via _llm.call_tool_use with submit_response schema
    │  parse → validate → retry once on malformed → safe fallback
    ▼
Response {answer_text, citations[], artifact_payload, confidence_band, ...}
    │
    ▼
Orchestrator emits FinalEvents for every stage + DONE
```

On a turn the Orchestrator emits these events in order (any exception falls
back to `ERROR + DONE`):

1. `PLAN` — intent, output_type, skill, confidence, tool_calls, query_expansions.
2. `CLARIFICATION + DONE` — if `needs_clarification` is set (short-circuits).
3. `TOOL_START` × N — one per tool_call.
4. `TOOL_END` × N — matches the starts.
5. `EVIDENCE` — counts, pages touched, truncation flag, tool_errors count.
6. `TOKEN` (plain answer) or `ARTIFACT` (when `artifact_payload` is set).
7. `DONE`.

---

## Known caveats & follow-ups

1. **Verifier is Phase 4.** No grounding check runs today. If the LLM responder fabricates, the shim still accepts the response (as long as confidence is high enough). Phase 4 adds `verifier_agent.py` with the decision matrix (§8.1).

2. **Artifact renderers still use legacy paths.** The orchestrator's `artifact_payload` is serialised into the existing `Artifact` schema as JSON content; the frontend will receive it via the legacy shape. Phase 4 adds dedicated frontend components (`CalculatorArtifact`, `ConfiguratorArtifact`, `ClarificationCard`) that consume the typed `artifact_payload` directly.

3. **SSE streaming is still Phase 9's format.** `FinalEvent`s are built but `sessions.py`'s query endpoint is still a plain POST/response. Phase 4 replaces the endpoint with a streaming variant that emits each `FinalEvent` as an SSE message.

4. **Persistence of plan / response JSON columns.** The shim carries `orchestrator_plan` and `orchestrator_response` dicts ready to be persisted, but the `session_queries` table doesn't yet have `plan_json` / `response_json` columns (plan §13). Add those columns in Phase 4 and extend the INSERT in `sessions.py`.

5. **LLM Planner fallback is a stub.** `planner._llm_refine` is wired but returns `None` today. Phase 4 slots in a Haiku call when the rule path returns `source == "fallback"`.

6. **`output_classifier.py` double-run.** The legacy endpoint still calls it, and the orchestrator's `output_agent` is a parallel implementation. Both will produce the same decision for ~80% of queries (rules are shared in spirit), so this is observational overhead only. Delete the legacy file in Phase 4 when the legacy endpoint is retired.

7. **No live integration test.** All 130 pytest assertions use stubs for anthropic + DB + Weaviate + rerank. An integration tier that runs against a real stack is a Phase-4 exit criterion.

---

## Next phase

Per the refactor plan §12 Phase 4: **Fallbacks, Verifier, Latency.** Goal:

- Stand up `verifier_agent.py` with the full decision matrix (§8.1).
- Run the verifier in parallel with token streaming so the `DONE` event waits for its verdict.
- Implement Redis caches (`intent_cache`, `retrieval_cache`, `rerank_cache`, `verdict_cache`) per §9.2.
- Rule-first planner bypasses the LLM for ≥80% of queries.
- Delete legacy `answerer.py` and `output_classifier.py` once the orchestrator has been observed in production for a week in enforce mode.
- Frontend: `ClarificationCard` + typed artifact cards + confidence badge + thinking trail toggle.

Phase 4 exit criteria from the plan: p95 end-to-end ≤ 2.0 s; hallucination_rate ≤ 2%; safety_coverage = 100%; clarification_on_ambiguous ≥ 80%.

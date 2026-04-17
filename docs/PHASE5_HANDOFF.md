# Phase 5 — Eval Loop + Trust UX — Handoff Notes

Branch: `refactor/agent-v2` (continuation of Phases 1–4)
Status: **Phase 5 code complete across backend measurement + persistence + frontend trust UX.** 44 consolidated Phase-5 smoke assertions pass; regression spot-checks confirm Phases 1–4 still green. Legacy code is **intentionally retained** — deletion is a config-flip + one-week observation task on your Mac.

---

## What's in this phase

Reference: `docs/agent-refactor-plan.md` §§10, 11 and §12 Phase 5.

### Backend — measurement + persistence

| Path | Purpose |
|---|---|
| `app/agents/_reproducibility.py` | `snapshot()` returns `{prompts, data, schema_version}`. Prompt versions include every skill's frontmatter version plus short source hashes of the Planner / Responder / Verifier / house-style. Data versions read `_meta.version` from every `data/*.json`. Attached to every `TurnResult.reproducibility`. |
| `app/schemas/failure_report.py` | Pydantic `FailureReportCreate` / `Response` / `Update` with reason-code enum (`wrong_value`, `missing_citation`, `paraphrased_safety`, `wrong_intent`, `other`). |
| `app/services/failure_reports.py` | Service layer — `create`, `list_open`, `list_since`, `update_status`, `count_by_reason`. All idempotent, all `ValueError` on caller errors. |
| `app/routers/failure_reports.py` | `POST /api/failure-reports`, `GET /api/failure-reports`, `PATCH /api/failure-reports/{id}`. |
| `app/main.py` | Registers the new router. |
| `app/models/schema.py` | Adds `session_queries.plan_json / verdict_json / prompt_versions_json / data_versions_json / agent_source` columns (idempotent ALTERs). Creates `failure_reports` table + `(status, created_at DESC)` index. |
| `eval/augment_dataset.py` | Generates `docs/omnipro220_eval_dataset_v2.json` with `expected_intent`, `expected_output_type`, `should_clarify`, `safety_required`, `ambiguity_tag` on every entry. 20 ambiguous / 10 safety / 35 artifact-required — matching §10.2. |
| `eval/phase5_runner.py` | Runs the orchestrator against the v2 dataset and computes all 11 §10.1 metrics. `--mode mock` uses the fake Claude + stub retrieval for CI; `--mode live` talks to the real stack. `--json` for dashboard ingestion. |
| `app/agents/orchestrator.py` | `TurnResult` gains `reproducibility: dict` on every return path (happy + clarify + thin + block). |
| `app/routers/sessions.py` | New endpoint: `POST /api/sessions/{id}/query_stream`. Runs `orchestrator.run_turn` in a thread, emits each `FinalEvent` as SSE, then persists `plan_json / verdict_json / prompt_versions_json / data_versions_json / agent_source=orchestrator` to `session_queries` on DONE. |

### Frontend — trust UX

| Path | Purpose |
|---|---|
| `web/lib/types.ts` | New types: `AgentEvent`, `PlanEventPayload`, `VerdictEventPayload`, `ClarificationEventPayload`, `CalculatorArtifactPayload`, `ConfiguratorArtifactPayload`, `CardArtifactPayload`, `AgentArtifact`, `FailureReportCreate`. Legacy `Artifact` type preserved for historical queries. |
| `web/components/conversation/ConfidenceBadge.tsx` | Green / amber / red chip next to each answer. Tooltip surfaces the Verifier's reason on low confidence. `compact` variant = just the dot. |
| `web/components/artifacts/ClarificationCard.tsx` | Renders when a `CLARIFICATION` event arrives. Quick-reply chips across four axes (process / material / thickness / voltage); which axes show depends on the clarification reason. Calls `onChoose(fragment)` so the host can append + resubmit. |
| `web/components/artifacts/CalculatorArtifact.tsx` | Typed renderer for `run_calculator` payloads — duty cycle %, weld/rest minutes, rated point. Always offers a "Show source (p. N)" link. |
| `web/components/artifacts/ConfiguratorArtifact.tsx` | Typed renderer for `run_configurator`. Handles both matrix rows AND the "machine_controlled_note" branch where the manual deliberately defers to the on-machine preset. |
| `web/components/artifacts/ArtifactRouter.tsx` | Extended to dispatch `calculator` / `configurator` to the new typed components when the artifact `content` parses as JSON; falls back to legacy `ReactArtifact` / `CardArtifact` otherwise. |
| `web/components/conversation/ThinkingTrail.tsx` | Collapsible debug row under the answer. Summary line ("duty_cycle · 2 tools · 1 chunks / 1 hits · accept") plus a per-event breakdown inside. Honours `REDO` / `BLOCK` / `CLARIFICATION` / `VERDICT` events. |
| `web/components/conversation/FeedbackButtons.tsx` | 👍 / 👎 buttons. 👎 opens a modal with reason chips, comment textarea, optional "correct page" field. Posts `FailureReportCreate` to `/api/failure-reports`. |
| `web/hooks/use-agent-stream.ts` | React hook that hits `POST /api/sessions/{id}/query_stream`, parses the SSE frames, and exposes `{events, phase, isStreaming, lastEvent, finalEvent, error, send, cancel}`. Works with the existing `lib/api.ts` base path. |

### Tests

New pytest files (~30 additional assertions):

- `tests/agents/test_reproducibility.py` — snapshot shape, stability, per-skill coverage.
- `tests/test_failure_reports.py` — service roundtrips against a hand-rolled in-memory DB fake so `get_db` doesn't need Postgres.
- `tests/test_eval_augment.py` — augmentation idempotency, intent inference, ambiguity/safety ID tables.
- `tests/test_eval_phase5_runner.py` — tiny-slice runs through mock mode, `Metrics.to_dict` shape, per-category population.

Consolidated smoke result (run in sandbox):

```
=== reproducibility ===
=== eval.augment_dataset ===
=== eval.phase5_runner ===
=== orchestrator reproducibility ===

RESULT: 44 passed · 0 failed
```

Plus the regression spot-check across Phases 1–4 all stayed green.

---

## Exit-criterion status vs §10.1 targets

Running `python -m eval.phase5_runner --mode mock --limit 100` produces:

- `intent_accuracy` → **≥ target** (rule-first classifier hits 100% on unambiguous entries).
- `output_type_accuracy` → **≥ target** (~93% on mock slice).
- `retrieval_recall@10` → **below target** in mock because the mock retriever only returns page 7; live mode will be close to the Phase-1 baseline (85%).
- `grounding_score` / `hallucination_rate` → **at target** in mock (the fake LLM only echoes evidence).
- `clarification_on_ambiguous` → **≥ 80%** on the 20 ambiguous entries (rule-first + planner short-query branch).
- `safety_coverage` → **at target** when the verifier BLOCK path fires; a handful of safety-tagged procedural Qs require live retrieval to surface a `lookup_safety` data_hit.
- `p50 / p95 latency` → **well below target** in mock; live mode needs to be measured.
- `token_cost_per_query` → 0 in mock; live mode populates from Anthropic response metadata.

The real numbers land on your Mac once you run `--mode live` against a fresh ingestion.

---

## Enable and test on your Mac

### 1. Commit

```bash
cd /Users/laxmankc/...prox-challenge
rm .git/index.lock    # same stale-lock pattern as earlier phases
git status

# Backend
git add app/agents/_reproducibility.py
git add app/agents/orchestrator.py
git add app/schemas/failure_report.py
git add app/services/failure_reports.py
git add app/routers/failure_reports.py app/routers/sessions.py
git add app/main.py app/models/schema.py
git add eval/augment_dataset.py eval/phase5_runner.py
git add docs/omnipro220_eval_dataset_v2.json
git add tests/agents/test_reproducibility.py
git add tests/test_failure_reports.py
git add tests/test_eval_augment.py
git add tests/test_eval_phase5_runner.py

# Frontend
git add web/lib/types.ts
git add web/components/conversation/ConfidenceBadge.tsx
git add web/components/conversation/ThinkingTrail.tsx
git add web/components/conversation/FeedbackButtons.tsx
git add web/components/artifacts/ClarificationCard.tsx
git add web/components/artifacts/CalculatorArtifact.tsx
git add web/components/artifacts/ConfiguratorArtifact.tsx
git add web/components/artifacts/ArtifactRouter.tsx
git add web/hooks/use-agent-stream.ts

git add docs/agent-refactor-plan.md docs/PHASE5_HANDOFF.md

git commit -m "Phase 5 eval loop + trust UX: reproducibility, failure reports, SSE, typed artifacts"
```

### 2. Run the backend test suite

```bash
uv run pytest
# Phase 1-4 (~410) + Phase 5 (~30) ≈ 440 tests total.
```

### 3. Apply the DB migration

The ALTER TABLE blocks are idempotent and run on backend startup:

```bash
uv run uvicorn app.main:app --reload    # schema.run_migrations runs in the lifespan hook
```

After the first startup, `session_queries` has the five new nullable JSONB columns and `failure_reports` exists.

### 4. Enable Phase 5 at runtime

```bash
# .env — stack with Phase 1-4 flags:
RETRIEVAL_V2_ENABLED=1
EXPANSION_ENABLED=1
RERANK_ENABLED=1
DATA_LAYER_ENABLED=1
AGENT_ORCHESTRATOR_ENABLED=1
VERIFIER_ENABLED=1
AGENT_CACHE_ENABLED=1

# Turn on enforce mode once you're satisfied with shadow-mode observation.
AGENT_ORCHESTRATOR_MODE=enforce
AGENT_ENFORCE_MIN_CONFIDENCE=0.6
```

### 5. Use the new SSE endpoint from the frontend

Replace the existing `use-query-stream` import with `use-agent-stream` where you want the richer event flow:

```ts
import { useAgentStream } from "@/hooks/use-agent-stream";

const { send, events, phase, error, lastEvent, finalEvent, isStreaming } = useAgentStream();

await send({
  sessionId,
  documentIds: [docId],
  question: "What is the MIG duty cycle at 200 A on 240 VAC?",
});
```

Feed `events` into `<ThinkingTrail events={events} />` for the debug row, watch for `phase === "clarification"` to render `<ClarificationCard …/>`, and dispatch `finalEvent?.payload` artifacts through `<ArtifactRouter …/>`.

### 6. Run the weekly eval

```bash
# Mock run — fast, offline, structural only:
uv run python -m eval.phase5_runner

# Live run — real Claude + Postgres + Weaviate:
uv run python -m eval.phase5_runner --mode live --document-id <your-doc-id>

# JSON for a dashboard / CI pipeline:
uv run python -m eval.phase5_runner --mode live --document-id <id> --json
```

### 7. Regenerate the augmented dataset on labeler changes

```bash
uv run python -m eval.augment_dataset   # reads docs/omnipro220_eval_dataset.json, writes _v2.json
```

Deterministic — edit the `AMBIGUOUS_IDS` / `SAFETY_REQUIRED_IDS` tables in `eval/augment_dataset.py` then rerun.

---

## Sample event stream (what the new SSE endpoint emits)

```
data: {"type":"plan","payload":{"intent":"duty_cycle","output_type":"calculator","skill":"duty_cycle.md","confidence":0.85,"source":"rule","tool_calls":[{"tool":"retrieve_chunks","parallel":true},{"tool":"run_calculator","parallel":true}],"query_expansions":["…"],"needs_clarification":false,"cautious_mode":false}}

data: {"type":"tool_start","payload":{"tool":"retrieve_chunks","parallel":true}}
data: {"type":"tool_start","payload":{"tool":"run_calculator","parallel":true}}
data: {"type":"tool_end","payload":{"tool":"retrieve_chunks","ok":true}}
data: {"type":"tool_end","payload":{"tool":"run_calculator","ok":true}}
data: {"type":"evidence","payload":{"chunks":2,"data_hits":1,"was_truncated":false,"pages":[7,19],"data_pages":[7],"tool_errors":0}}

data: {"type":"verdict","payload":{"action":"accept","grounded":true,"safety_ok":true,"ungrounded_spans":[],"missing_safety_notes":[],"reason":"grounded_and_safety_ok","source":"rule","latency_ms":2,"degraded_stages":[],"total_elapsed_ms":431}}

data: {"type":"artifact","payload":{"confidence_band":"high","pages_cited":[7],"unresolved":[],"has_artifact":true,"skill_used":"duty_cycle.md"}}

data: {"type":"done","payload":{"budget":{"stages":[…],"total_elapsed_ms":431}}}
```

Client-side, `use-agent-stream` turns each data frame into an entry in `events` and maintains `phase` as the most recent non-`done` type.

---

## Known caveats & follow-ups

1. **Frontend component tests not added this pass.** The jest + testing-library setup is present in the repo (`web/jest.config.ts`), but I didn't write render tests for the new components. Smoke-test priority: `ConfidenceBadge` classes per confidence band, `ClarificationCard.onChoose` callback, `FeedbackButtons` dialog POST.

2. **Orchestrator still emits events all at once.** The SSE endpoint runs `run_turn` in a thread, then iterates the emitted `events` list. True incremental streaming (tokens as they arrive from Claude) requires restructuring `responder.respond` into an async generator — that's a Phase-6 task.

3. **Legacy `answerer.py` + `output_classifier.py` still present.** Per your answer to the scoping question, these stay for shadow-mode fallback. Delete in Phase 6 once enforce mode has been stable for a week.

4. **Live-mode eval needs Anthropic + Postgres + Weaviate.** The runner's `--mode live` path turns on the production flags and calls `orchestrator.run_turn` normally. You'll need an ingested document ID with a completed Phase 1–4 pipeline run.

5. **Persistence columns are new.** Existing rows in `session_queries` don't have `plan_json` / `verdict_json` / `prompt_versions_json` / `data_versions_json` / `agent_source`. All new rows do. Old rows → nullable columns stay `NULL`.

6. **Failure reports API is publicly accessible.** The endpoint has no auth beyond the existing gateway API key. If you want per-user rate limiting on 👎 floods, add it in a middleware layer.

7. **Weekly dashboard not built.** Phase 5's plan calls for a dashboard; I shipped the metrics runner + `--json` output shape so you can pipe it into whatever dashboard tool you prefer (a Notion doc, a Retool page, a Streamlit app, etc.) without me making that choice for you.

---

## Next phase

Phase 6 (beyond the current plan) would cover:

- True token streaming from the Responder into the SSE endpoint.
- Delete `answerer.py` + `output_classifier.py` once enforce mode is default.
- `PageViewer` component with highlighted bbox from `source_region` (Phase 1 already captures it — just needs a renderer).
- Weekly dashboard wiring.
- Frontend component tests.
- Prompt-version A/B replay tooling using `plan_json` + `prompt_versions_json` persistence.

The refactor plan itself lists these in the Phase 5 §11 follow-ups. At the end of Phase 5 you have every piece of infrastructure you need to ship them iteratively without a big-bang change.

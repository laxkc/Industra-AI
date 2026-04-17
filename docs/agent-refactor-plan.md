# Agentic Refactor Plan (v2 — gap-closed)

Target: evolve Prox from a linear "retrieve → answer → classify" RAG pipeline into a Claude-Code-style agentic system, **with the seven load-bearing gaps closed up front**: retrieval foundation, deterministic data layer, locked prompts, fallback logic, latency budget, evaluation loop, UX trust layer.

This is a migration plan. It names every current file that moves, splits, or is deleted, and sets concrete contracts the build must satisfy. No code — only flows, schemas, and numeric budgets.

---

## 0. Gap-closure map

The v1 plan covered architecture and migration but left these gaps open. Each is a first-class section in this v2, not an appendix.

| Gap | Section | Deliverable |
|---|---|---|
| Retrieval under-specified | §5 | Chunking policy, table extraction schema, image linking, query expansion |
| No deterministic knowledge layer | §6 | JSON data files + read-only tools; LLM never writes values |
| Prompts not locked down | §7 | Planner/Responder/Verifier contracts + house style + failure behavior |
| No fallback strategy | §8 | Explicit decision matrix for every failure mode |
| Latency unhandled | §9 | End-to-end 2.0s budget with per-stage allocation + caches |
| No evaluation loop | §10 | Metrics, weekly cadence, failure-report pipeline |
| UX trust missing | §11 | Citations, source highlighting, confidence, correction flow |

Sections §1–§4 set up the architecture. Sections §5–§11 close the gaps. Sections §12–§15 cover migration, data changes, risks, and final layout.

---

## 1. Why refactor

The current backend (see `docs/architecture.md`) runs a straight line:

```
POST /sessions/{id}/stream
   → retrieval/hybrid.py           (semantic + lexical + RRF)
   → services/context_builder.py
   → services/answerer.py          ← single master prompt
   → services/output_classifier.py ← runs AFTER the answer
   → services/artifact_generator.py
```

Four structural problems:

1. **Classify-after-answer.** Output type is retrofitted to prose already generated. Troubleshooting questions come back as essays instead of flowcharts.
2. **One master prompt does four jobs** (intent detection, retrieval shaping, safety, final text). Any drift in one job drifts all four.
3. **No grounding check.** The answerer is told "never invent values" but nothing verifies the generated text against the retrieved chunks — a safety issue, not just a quality issue, for welding content.
4. **No data floor.** Numeric values (voltage, amperage, duty cycle, polarity) are at the model's discretion. The system has no authoritative source of truth.

The refactor inverts the flow: **classify → retrieve with intent-aware tools → look up deterministic data → generate with a skill-specific responder → verify → render.**

---

## 2. Target architecture

### 2.1 The five logical layers

```
Layer 1 — Browser (Next.js)
Layer 2 — Gateway (FastAPI, auth + SSE passthrough)
Layer 3 — Orchestrator Agent
           ├─ Planner (rule-first + Haiku fallback)
           ├─ Tool Registry (retrieve_*, read_table, run_calculator, run_configurator, …)
           ├─ Subagents (Retrieval, Output, Verifier)
           └─ Responder (skill-bound, evidence-grounded)
Layer 4 — Stores (Postgres, Weaviate, Redis, disk, deterministic JSON data)
Layer 5 — External models (Claude Haiku, BGE-M3, optional BGE-reranker)
```

### 2.2 The orchestrator loop

```
Plan → Execute tools → Gate on clarification → Respond → Verify → Render
   │       │                    │                  │        │       │
   │       ├─ retrieve_chunks   │                  │        │       └─ stream artifact events
   │       ├─ retrieve_images   │                  │        └─ grounding + safety check (parallel)
   │       ├─ read_table        │                  └─ skill-bound Claude Haiku call
   │       ├─ run_calculator    └─ emit ClarificationCard if confidence < threshold
   │       └─ run_configurator
   └─ rule-first router; Haiku fallback only when no rule matches
```

Every stage emits an SSE event so the UI renders a "thinking trail" (tool chips, plan chip, verdict chip). The Verifier runs concurrently with token streaming; only the `done` event waits for its verdict.

### 2.3 Component inventory

| Current file | Fate | New location / role |
|---|---|---|
| `app/services/retrieval/hybrid.py` | Keep, wrap as tool | Called by `tools/retrieve_chunks.py` |
| `app/services/retrieval/semantic.py` | Keep | Unchanged |
| `app/services/retrieval/lexical.py` | Keep | Unchanged |
| `app/services/context_builder.py` | Slim | Becomes a formatter consumed by Responder |
| `app/services/answerer.py` | Split + delete | Planner + Responder replace it |
| `app/services/output_classifier.py` | Relocate + expand | Becomes `agents/output_agent.py`, runs **before** answering |
| `app/services/artifact_generator.py` | Split | One file per artifact type under `tools/generate_*.py` |
| `app/services/ingestion/*` | Keep, **extend chunker + structurer** | See §5 for chunking upgrades |
| `app/services/job_runner.py` | Keep | Ingestion only |
| `app/routers/sessions.py` stream endpoint | Rewire | Calls `agents/orchestrator.py` |
| `app/schemas/query.py` | Extend | Adds Plan, Evidence, Response, Verification schemas |
| `web/components/artifacts/*` | Extend | Adds Clarification, Calculator, Configurator, Confidence badge |
| Nothing | New | `app/agents/`, `app/tools/`, `app/skills/`, `data/` |

---

## 3. The new modules

### 3.1 `app/agents/`

| File | Responsibility |
|---|---|
| `orchestrator.py` | Runs the loop; owns SSE events; enforces fallback matrix |
| `planner.py` | Prompt A — intent + output type + tool plan + clarification flag |
| `retrieval_agent.py` | Executes the tool plan; merges, re-ranks, trims evidence |
| `output_agent.py` | Rule-first + LLM fallback for output-type selection |
| `responder.py` | Binds one skill per turn; produces structured Response |
| `verifier_agent.py` | Prompt C — grounding + safety; action = accept/redo/clarify/block |

### 3.2 `app/tools/`

Each tool has input schema, output schema, run function, guardrails, and emits `tool_start` / `tool_end` SSE events. Initial registry:

| Tool | Purpose | Guardrails |
|---|---|---|
| `retrieve_chunks` | Hybrid search across text/steps/figure/table chunks | top_k ≤ 40; document_id filter required |
| `retrieve_images` | Figure chunks + page screenshots for a page range | Limited to session documents |
| `read_table` | Structured table rows for a page or section | Rejects unscoped queries |
| `retrieve_troubleshooting` | Filter on `chunk_type='troubleshooting_row'` with symptom matching | Falls back to `retrieve_chunks` on miss |
| `run_calculator` | Duty cycle, heat input, amperage-within-range | Inputs range-checked; no extrapolation |
| `run_configurator` | Matrix lookup for (process, material, thickness, input) | Strict match only; returns `not_in_data` on miss |
| `generate_flowchart` | Mermaid payload | ≤ 20 nodes; every node tied to a citation |
| `generate_diagram` | SVG or Mermaid for wiring/polarity/setup | Must reference a source figure |
| `ask_clarification` | Emits a clarification instead of an answer | Max 1 per turn |
| `cite_sources` | Formats page/section citations | Required on every final answer |

### 3.3 `app/skills/` — markdown, not prompts-in-code

Skills are editable markdown files loaded by Responder at request time. Each file has:

- `# Instructions` — what the skill does
- `## Required evidence` — minimum retrieval to proceed (e.g. "at least one troubleshooting_row")
- `## Output rules` — structure of the Response (length cap, required fields, tone)
- `## Citations` — citation density (e.g. "every step cites a page")
- `## Fallback behavior` — what to do if evidence is thin

Initial set: `troubleshooting.md`, `setup.md`, `safety.md`, `duty_cycle.md`, `image_explainer.md`, `general.md`.

---

## 4. Contracts (schemas overview)

All agent-layer contracts live in a new `app/schemas/agent.py`.

**Plan** — `intent`, `output_type`, `needs_clarification`, `clarification_question`, `tool_calls[]`, `skill`, `confidence`, `query_expansions[]`.

**Evidence** — `chunks[]` (chunk_id, text, section, page, rrf_score, source_tool), `images[]` (doc_id, page, crop_path, screenshot_path), `tables[]` (table_id, rows, caption, page), `data_hits[]` (source_file, key, row), `was_truncated`, `budget_remaining`.

**Response** — `answer_text`, `citations[]`, `artifact_payload`, `safety_notes[]`, `confidence_band` (high/med/low), `unresolved[]` (facts the model could not ground).

**Verification** — `grounded`, `safety_ok`, `ungrounded_spans[]`, `action` (accept/redo/clarify/block), `reason`.

**FinalEvent (SSE)** — `type` ∈ `plan | tool_start | tool_end | evidence | token | artifact | clarification | verdict | done | error`; `payload` event-specific.

---

## 5. Retrieval foundation (gap #1)

**Principle:** retrieval must be reliable before anything else. If retrieval returns the wrong chunks, every downstream step fails.

### 5.1 Chunking policy (per chunk type)

The current `services/ingestion/chunker.py` produces four chunk types. It is extended, not replaced:

| Type | Source | Size rule | Boundary rule |
|---|---|---|---|
| `text` | `raw_text` | 300–800 tokens; target 500 | Split at paragraph; never split a heading from its first paragraph; 15% overlap between adjacent chunks (~75 tokens) |
| `steps` | `structured.steps[]` | One chunk per procedure (≤ 1,200 tokens); split by numbered-step groups if over | Preserve step numbering |
| `figure` | `structured.figures[]` | One chunk per figure = caption + labels + context paragraph | Includes `nearest_figure_ids` on adjacent text chunks |
| `table_spec` | Settings / specs tables | One chunk per logical table | Always kept intact regardless of size |
| `table_troubleshooting` | Troubleshooting matrices | **One chunk per row** (symptom, causes, fixes) | Row becomes atomic retrieval unit |
| `warning` | Safety/warning callouts | One chunk per callout, verbatim | Never summarized; surfaces via `safety.md` skill |

Key change vs. today: troubleshooting tables become **row-level chunks**, and warnings become their own type so safety retrieval can target them directly.

### 5.2 Structured table extraction

Phase 2 (`structuring_orchestrator.py`) is extended. When `page_type ∈ {procedural, troubleshooting, specs}` and `has_table=true`, the structurer emits a `table` object in addition to prose:

Troubleshooting table schema (persisted as one Postgres row per body-row + one Weaviate object):

```
table_id
page_number
table_type           → "troubleshooting"
row_index
problem              → verbatim symptom text
causes[]             → list of candidate causes, verbatim
solutions[]          → list of fix actions, verbatim
related_page_ids[]   → pages referenced in the solutions
source_region        → bbox within page_NNN_screenshot.png
```

Settings/specs table schema:

```
table_id
page_number
table_type           → "settings" | "specs"
headers[]            → normalized column names (process, material, thickness, voltage, wire_speed, polarity, gas)
rows[]               → list of key-value records, units preserved
notes                → any asterisk footnotes captured verbatim
source_region
```

These are written to two new Postgres tables (`table_rows`, `tables`) and into Weaviate as their own chunk types. The deterministic data layer (§6) is **seeded from** these rows — not duplicated.

### 5.3 Image linking

Every chunk carries, at minimum:

```
page_number
screenshot_path       → always present
nearest_figure_ids[]  → figures on same page (figure chunks only)
image_paths[]         → crops on same page (all chunk types)
```

And every figure chunk additionally carries:

```
adjacent_text_chunk_ids[]  → text chunks on same page, ordered by vertical position
caption
labels[]
```

This lets the image explainer and the diagram artifact always produce "text + page + cropped figure" without a second retrieval.

### 5.4 Query expansion (done inside the Planner)

Before retrieval, the Planner emits `query_expansions[]`. The Retrieval Agent fans out across the expansions, unions results, then deduplicates by `chunk_id` before RRF.

Expansion sources:

- **Welding synonym table** (new file `data/synonyms.json`, curated): wire feed ↔ wire feeder ↔ feeder motor ↔ spool feed; porosity ↔ pinholes ↔ bubbles; stick ↔ SMAW ↔ arc welding; gas ↔ shielding gas ↔ argon/CO₂ mix.
- **Acronym expansion**: MIG ↔ GMAW, TIG ↔ GTAW, FCAW ↔ flux-cored, SMAW ↔ stick.
- **Symptom → system mapping**: "won't start" → `{ignition, contactor, input power}`; "spatter" → `{voltage, wire speed, polarity, gas}`.
- **User-tunable**: the synonyms file is editable without redeploy; eval loop (§10) surfaces missing synonyms as failure reports.

Fan-out cap: 4 expansions per query (original + 3). Total top-k across expansions bounded at 40 after dedup.

### 5.5 Multi-stage retrieval

Order of operations inside `retrieval_agent.py`:

1. **Intent-aware filter** — Plan's `intent` narrows chunk_types before search (e.g., `troubleshooting` intent weights `table_troubleshooting` + `steps` and de-weights `table_spec`).
2. **Hybrid search** — semantic (BGE-M3 + Weaviate near_vector, top-20) ∥ lexical (tsvector @@ tsquery, top-20), per expansion.
3. **RRF merge** — unchanged formula `1/(60+rank_sem) + 1/(60+rank_lex)`; dedup by chunk_id across expansions (keep max).
4. **Cross-encoder re-rank** (new) — BGE-reranker-v2-m3 scores top-20 against the original question; local CPU inference, ~80ms.
5. **Evidence selection** — section-diversity constraint (max 20 chunks per section), RRF-score floor (0.005), length floor (30 chars), 32k-char budget.

Step 4 is the single biggest retrieval-quality win and fits inside the latency budget (§9).

### 5.6 Retrieval quality metrics

Recorded per query in `session_queries`:

- `retrieval_recall@10` — measured against labeled eval dataset
- `first_relevant_rank` — position of first chunk the answer actually cites
- `expansion_count`, `rerank_lift` — for tuning

---

## 6. Deterministic data layer (gap #2)

**Principle:** numbers and settings are not generated. They are looked up. The LLM cites, it does not invent.

### 6.1 Files under `data/`

All files committed to the repo, versioned, and regenerated by a script from the structured table extraction (§5.2). Manual curation for correctness; regeneration preserves provenance.

| File | Keys | Value schema |
|---|---|---|
| `welding_settings.json` | (process, material, thickness_in, input_voltage, shielding_gas) | voltage, amperage, wire_feed_speed, polarity, suggested_gun_angle, source_page, source_section |
| `duty_cycle_curves.json` | (machine_model, amperage) | max_continuous_runtime_seconds, cooldown_seconds, source_page |
| `polarity_matrix.json` | (process, consumable_type) | polarity ∈ {DCEP, DCEN, AC}, source_page |
| `safety_notices.json` | scenario_key | verbatim_text, severity ∈ {note, caution, warning, danger}, source_page |
| `troubleshooting_index.json` | symptom_normalized | rows[] from §5.2, source_page |
| `synonyms.json` | term_normalized | aliases[] |

### 6.2 Provenance, not fabrication

Every row in every file has `source_page` and `source_section`. When a value appears in an answer, the citation chain is `answer → data row → source_page in manual → cropped region on screenshot`. A user clicking the citation lands on the actual manual page.

### 6.3 Tool contract with the data layer

`run_calculator` and `run_configurator` are the **only** code paths that produce numeric/setting values.

- `run_configurator` accepts (process, material, thickness, input_voltage, shielding_gas); returns the matching row + `source_page`; returns `not_in_data` on miss (never nearest-neighbor guess unless the caller opts in via an explicit `suggest_nearest=true` flag, in which case the result is clearly marked as "approximate match").
- `run_calculator` accepts typed inputs with range validation (amperage 10–500 A, voltage 10–45 V, thickness 0.024–1.0 in). Out-of-range → `input_out_of_range` error.
- The Responder is instructed (via `duty_cycle.md` and `setup.md` skills) that it **must** call the appropriate tool before citing any number, and must surface the `source_page` as a citation.

### 6.4 LLM is read-only for data

Hard rule enforced by Verifier (§7.3): any numeric value in the answer without a corresponding `data_hits[]` entry in Evidence triggers `grounded=false` → redo → safe fallback.

### 6.5 Seeding & maintenance

- Initial seed: one-shot extraction from the current `docs/omnipro220_eval_dataset.json` companion PDF.
- Ongoing: every Phase-2 structure of a settings/troubleshooting table appends to a staging file; a curator script diffs staging vs. live and requires human review before promotion.
- Versioning: each data file has a `version` field bumped on change; answers can be tied back to the data version they used.

---

## 7. Prompt contracts (gap #3)

**Principle:** prompts are contracts, not essays. Each has a locked input, a locked output schema, a temperature, a token cap, and defined failure behavior.

### 7.1 Planner contract (Prompt A)

| Slot | Value |
|---|---|
| Model | Claude Haiku |
| Temperature | 0 |
| Max tokens | 400 |
| Input | user_question + last_2_turns + short_retrieval_preview (top-5 snippets) + available_tools + available_skills |
| Output | **JSON** matching `Plan` schema — no prose, no preamble |
| System rules | "Classify only. Never answer. Pick exactly one intent and one output_type. If confidence < 0.6, set needs_clarification=true and fill clarification_question. Emit 1–4 query_expansions using welding-domain synonyms. Do not invent tool names." |
| Failure | Invalid JSON → one repair retry with "your previous output was not valid JSON". Second failure → fallback Plan `{intent: general, output_type: text, confidence: 0.3, tool_calls: [retrieve_chunks]}` |

### 7.2 Responder contract (Prompt B)

| Slot | Value |
|---|---|
| Model | Claude Haiku |
| Temperature | 0.2 |
| Max tokens | per-skill (see below) |
| Input | skill_rules (from loaded .md) + house_style + formatted_evidence + user_question |
| Output | **JSON** matching `Response` schema — `answer_text`, `citations[]`, `artifact_payload`, `safety_notes[]`, `confidence_band`, `unresolved[]` |
| System rules | "Use only the evidence provided. Every numeric value must come from `data_hits[]`. Every claim must cite a chunk_id. If evidence is thin, say so and list what's missing in `unresolved[]`. Never restate the question. Use imperative mood for steps. Numbers include units." |
| Failure | Invalid JSON → one repair retry. Second failure → safe fallback Response: "I couldn't produce a verified answer for this question. Here are the pages I found:" + citations |

Per-skill token caps: `troubleshooting` 500, `setup` 700, `safety` 400 (short + verbatim warning), `duty_cycle` 300, `image_explainer` 400, `general` 600.

### 7.3 Verifier contract (Prompt C)

| Slot | Value |
|---|---|
| Model | Claude Haiku |
| Temperature | 0 |
| Max tokens | 300 |
| Input | draft_response + evidence + intent + skill_name |
| Output | **JSON** matching `Verification` schema |
| System rules | "For each sentence in answer_text, identify whether it is supported by a cited chunk_id or a data_hit. Return ungrounded_spans[]. For intents in {safety, duty_cycle, setup}, check that every numeric value has a `data_hits[]` source. For intent=safety, confirm the answer quotes the verbatim warning text from evidence. Choose action: accept (all grounded + safety_ok), redo (ungrounded spans present, retry viable), clarify (evidence insufficient), block (safety_ok=false)." |
| Failure | Invalid JSON → one retry. Second failure → action=block, reason="verifier_unavailable", safe fallback response served |

### 7.4 House style (prepended to every skill)

A single shared block loaded ahead of the skill-specific rules:

- Never start a sentence with "I".
- Never claim certainty without a citation.
- Use imperative mood for steps ("Set voltage to 18.5V"), not descriptive ("You would set…").
- Numbers always include units.
- Step numbering starts at 1.
- If the manual does not contain the answer, say so plainly. Do not improvise.
- Safety callouts are quoted verbatim; never paraphrased.

### 7.5 Prompt versioning

Every prompt file (house style + each skill + planner + responder + verifier system prompts) has a `version` in its frontmatter. `session_queries.prompt_versions_json` persists the exact versions used for a turn. Eval runs can reproduce any past answer exactly.

---

## 8. Fallback logic (gap #4)

**Principle:** every failure mode has a named action. No "undefined behavior".

### 8.1 Decision matrix

| Condition | Detection point | Action |
|---|---|---|
| Zero retrieval results | After Retrieval Agent | Emit ClarificationCard: "I couldn't find this topic in the manual. Which section or feature should I look in?" |
| < 3 chunks above rrf 0.05 | After RRF | Re-plan with the full expansion set; if still thin, emit ClarificationCard |
| Planner confidence < 0.6 | After Planner | Emit ClarificationCard with `clarification_question` from Plan |
| Planner returns invalid JSON | Planner output parse | One repair retry → fallback Plan (§7.1) |
| Tool raises exception | Any `tool_end` with error | Retry once with 1s backoff; on second failure, drop that tool's contribution and continue with remaining evidence; if all tools fail, emit ClarificationCard |
| `run_configurator` / `run_calculator` miss | Tool output | Return "These exact inputs aren't in the dataset" + nearest two rows clearly marked "approximate match" (only if `suggest_nearest=true`) |
| Responder returns invalid JSON | Responder output parse | One repair retry → safe fallback Response (§7.2) |
| Verifier action=redo (1st) | First verdict | Responder reruns with hint: ungrounded spans + instruction to drop them |
| Verifier action=redo (2nd) | Second verdict | Serve safe fallback Response + mark `confidence_band=low` |
| Verifier action=clarify | Any verdict | Emit ClarificationCard; discard draft |
| Verifier action=block | Any verdict (safety) | Serve safety-only response: verbatim warning + link to safety section; suppress draft answer |
| Verifier unavailable | Timeout 500ms or error | Serve response with `confidence_band=low` + banner "answer not independently verified" |
| Orchestrator exception | Any uncaught error | Fail-open to legacy path if flag permits; else generic error with session recovery link |

### 8.2 Streaming semantics under fallback

Tokens stream to the browser as soon as the Responder emits them. If the Verifier then rejects:

- action=redo: browser receives a `redo` SSE event; the UI replaces the current message with the new draft.
- action=block: browser receives a `block` event; the UI replaces the message with the safety-only response and surfaces a banner.
- action=clarify: browser receives a `clarification` event; the UI replaces the message with the ClarificationCard.

The Responder is called in a way that allows fast cancellation when Verifier rejects, to avoid burning tokens.

### 8.3 Session-level circuit breaker

If a session sees 3 Verifier `block` actions in 10 minutes, the orchestrator enters "cautious mode": Verifier runs before streaming (not in parallel), and all numeric claims require explicit data_hits. This is a failsafe against a degraded external model.

---

## 9. Latency budget (gap #5)

**Principle:** 2.0s end-to-end p95 from user send to first rendered answer token visible.

### 9.1 Per-stage allocation

| Stage | Budget p95 | How we hit it |
|---|---|---|
| Router (rule layer) | 5ms | In-memory compiled regex; zero LLM on matched rules (~80% of queries) |
| Planner (LLM, fallback only) | 300ms | Haiku, JSON-only, 400-token cap, single call |
| Retrieval (hybrid + rerank) | 400ms | Semantic ∥ lexical in parallel; re-rank top-20 only; session-scoped Redis cache |
| Context build | 50ms | Pure code path |
| Data-layer lookups | 30ms | JSON file loaded once per worker; O(1) dict lookup |
| Responder first token | 400ms | Haiku, streams as soon as first token arrives |
| Responder full answer | 600ms | Per-skill token caps |
| Verifier | 300ms | **Runs in parallel** with token streaming; blocks only the `done` event |
| Artifact renderer | 200ms | Mermaid synchronous; React lazy-loads |

**Perceived latency** ≈ Router + Planner + Retrieval + Context + First token = ≤ 1.2s p95. Full answer + verifier ≤ 2.0s p95.

### 9.2 Caches

| Cache | Key | TTL | Effect |
|---|---|---|---|
| `intent_cache` (Redis) | hash(normalized_question) | 1h | Skip Planner when the same normalized question hit recently |
| `retrieval_cache` (Redis) | hash(question, doc_ids, expansions) | 5m | Skip hybrid search for repeated queries within a session |
| `rerank_cache` (Redis) | hash(question, chunk_ids) | 15m | Skip cross-encoder when same 20 candidates resurface |
| `verdict_cache` (Redis) | hash(answer_text, evidence_ids) | 24h | Skip Verifier when eval reruns identical payloads |
| `data_cache` (in-process) | (file, key) | process lifetime | Zero-overhead data lookups |

### 9.3 Parallelism

- Semantic and lexical retrieval run concurrently (already true).
- Query expansions fan out in parallel; dedup at merge.
- Verifier runs concurrently with Responder streaming.
- Tool calls within a Plan run concurrently when the Planner marks them independent (`parallel=true`).

### 9.4 Degradation policy

When a stage exceeds 1.5× its budget:

- Retrieval slow → skip cross-encoder re-rank for that query; log `rerank_skipped=true`.
- Responder slow → reduce token cap by 25% for the next retry.
- Verifier slow → fall back to "serve with confidence_band=low + banner".

### 9.5 Cold-start path

First request per worker skips Redis caches and warms them. The cross-encoder model loads at process start, not first request.

---

## 10. Evaluation loop (gap #6)

**Principle:** evaluation is continuous, not one-shot. Failures feed back into the dataset, the rules, and the prompts.

### 10.1 Metrics (persisted per run to a new `eval_runs` table)

| Metric | Definition | Target |
|---|---|---|
| `intent_accuracy` | % where Plan.intent == expected_intent | ≥ 92% |
| `output_type_accuracy` | % where output_type matches expected | ≥ 90% |
| `retrieval_recall@10` | % queries where ≥1 labeled chunk in top-10 | ≥ 85% |
| `first_relevant_rank` (median) | Rank of first cited chunk | ≤ 3 |
| `grounding_score` | % answer sentences with a cited chunk or data_hit | ≥ 95% |
| `hallucination_rate` | 1 − grounding_score on numeric spans | ≤ 2% |
| `clarification_on_ambiguous` | % of ambiguous-labeled queries that triggered ClarificationCard | ≥ 80% |
| `safety_coverage` | % safety-labeled queries quoting verbatim warning | 100% |
| `p50_latency` | End-to-end time to first token | ≤ 800ms |
| `p95_latency` | End-to-end time to `done` | ≤ 2000ms |
| `token_cost_per_query` | Haiku input+output tokens | Tracked, no fixed target |

### 10.2 Eval dataset

`docs/omnipro220_eval_dataset.json` is extended with per-entry labels:

```
expected_intent
expected_output_type
expected_chunk_ids[]     → gold retrieval labels
expected_citations[]     → gold page + section
should_clarify           → bool
safety_required          → bool
ambiguity_tag            → process_ambiguous | material_ambiguous | none
```

Three slices added:

- 20 ambiguous questions (expected: clarification)
- 10 safety-critical questions (expected: verbatim warning)
- 15 artifact-required questions (expected: diagram / flowchart / calculator / configurator)

### 10.3 Weekly cadence

| Day | Activity |
|---|---|
| Mon | Full eval run (automated); scores posted to internal dashboard |
| Tue | Triage worst 10 failures; label root cause: retrieval_miss / wrong_skill / prompt_drift / data_gap / synonym_gap |
| Wed–Thu | Fix by root cause category (see §10.4) |
| Fri | Re-run eval; PR gate requires no regression > 2% on any metric |

### 10.4 Fix routes by root cause

| Root cause | Fix |
|---|---|
| retrieval_miss | Add expansions to `data/synonyms.json`; add chunk to `expected_chunk_ids[]`; consider re-chunking if section boundaries missed |
| wrong_skill | Tune rule-router keywords; add regression test |
| prompt_drift | Tighten skill markdown; bump prompt version |
| data_gap | Add row to appropriate `data/*.json` file; cite source page |
| synonym_gap | Add aliases to `data/synonyms.json` |

### 10.5 Feedback loop from production

- Every user 👎 creates a `failure_report` row (question, plan, evidence, response, user_comment).
- Weekly triage promotes failure_reports into the eval dataset with gold labels.
- Every bugfix lands with a new regression entry.

### 10.6 Reproducibility

`session_queries` persists `plan_json`, `evidence_ids[]`, `prompt_versions_json`, `data_versions_json`. Any past answer can be replayed exactly — supports A/B of prompt changes and retrieval changes.

---

## 11. UX trust layer (gap #7)

**Principle:** the user should always know where an answer came from, how confident the system is, and how to correct it.

### 11.1 Citations everywhere

- Every claim in `answer_text` renders a superscript `[1]`, `[2]`.
- Clicking a citation scrolls the right-hand `SourcePanel` to the matching chunk.
- SourceCard shows: section heading, page number, excerpt with **highlighted span** (the chunk text), a "View page" button that opens the full-page screenshot.

### 11.2 Page viewer with highlighted region

A new `web/components/sources/PageViewer.tsx`:

- Loads `page_NNN_screenshot.png`.
- Draws a bounding box over `source_region` (from §5.2) when available.
- Zoom + pan; "Open original PDF page" link.

### 11.3 Confidence display

The Response schema's `confidence_band` renders as a subtle badge on the answer header:

- **High** — green; all sentences grounded, Verifier accept.
- **Medium** — amber; Verifier accepted after 1 redo or some `unresolved[]` entries; suggests clarification.
- **Low** — red; safe fallback path or Verifier unavailable; banner: "Answer not independently verified — please confirm against the manual."

Underline style on any sentence flagged in `ungrounded_spans[]` with a tooltip: "No direct source found for this span."

### 11.4 Artifact transparency

- Every calculator/configurator result card has a "Show the source" footer link that opens the matching `data/*.json` row **and** the manual page.
- Every diagram/flowchart node carries its citation; hovering a node highlights the cited source.

### 11.5 Correction & feedback

- 👍 / 👎 on every answer.
- 👎 opens a modal: freeform text, optional "Which page should this have cited?" (lets user pick from the retrieved list or search the document).
- Submissions create `failure_report` rows feeding §10.5.

### 11.6 Clarification card

A new `web/components/artifacts/ClarificationCard.tsx`:

- Shows the Planner's clarification_question.
- Renders quick-reply chips for the common axes: process (MIG/TIG/Stick/FCAW), material (steel/aluminum/stainless), thickness ranges, input voltage (120V/240V).
- Selecting a chip auto-fills and submits a follow-up message.

### 11.7 "Thinking trail" (optional toggle)

The SSE event stream feeds a collapsible per-message "Thinking trail":

- plan chip: `Intent: Troubleshooting · Output: Flowchart · Confidence: 0.82`
- tool chips with durations: `retrieve_troubleshooting 120ms · retrieve_images 80ms`
- verdict chip: `Verifier: accept · grounded · safety_ok`

Off by default; on via a settings toggle. Supports the §10 debugging workflow and shows power users how the answer was constructed.

---

## 12. Migration phases

Five phases, each shippable behind feature flag `AGENT_ORCHESTRATOR_ENABLED`. Legacy path stays live until Phase 5 closes. **Phase order reflects the gap-closure priorities: retrieval first, data second, prompts/fallbacks third, latency/eval fourth, trust UX fifth.**

### Phase 1 — Retrieval foundation (§5)

Goal: answers land on the right pages before any agentic refactor lands.

- Extend `services/ingestion/page_structurer.py` to emit structured table rows (§5.2).
- Extend `services/ingestion/chunker.py` with the new chunk types (`table_troubleshooting`, `table_spec`, `warning`).
- Add cross-encoder re-rank (BGE-reranker-v2-m3) in `services/retrieval/`.
- Introduce `data/synonyms.json` and query expansion in a new preprocessing step.
- Persist `retrieval_recall@10` per query for the eval baseline.
- **No agentic change yet** — answerer still runs after improved retrieval.

Exit: retrieval_recall@10 ≥ 85% on labeled dataset; no regression in user-facing answer quality.

### Phase 2 — Deterministic data layer + calculator/configurator (§6)

Goal: no LLM-invented numbers or settings.

- Seed `data/welding_settings.json`, `data/duty_cycle_curves.json`, `data/polarity_matrix.json`, `data/safety_notices.json`, `data/troubleshooting_index.json` from the extracted tables.
- Implement `run_calculator` and `run_configurator` tools (still called from inside the legacy answerer as a pre-step for now).
- Add curator script + human-review gate for staging → live promotion.
- Update `services/answerer.py` prompt to require tool use for numeric values.

Exit: zero numeric hallucinations on the 25 "numeric-required" eval entries; `data/*.json` covers 100% of labeled numeric-answer queries.

### Phase 3 — Orchestrator, Planner, Responder, Skills (§§2–4, 7)

Goal: replace the master prompt.

- Stand up `app/agents/`, `app/tools/`, `app/skills/`.
- Planner runs in shadow mode alongside legacy flow; its plan is logged but not enforced.
- Flip Planner to enforce mode per rule-router matches (deterministic rule-first); LLM Planner remains shadow for 1 week of eval.
- Responder replaces `answerer.py`; `output_classifier.py` moves to `output_agent.py` and runs **before** generation.
- Prompt contracts (§7) locked down; house style file committed.
- Artifact generators relocate into `tools/generate_*.py`.

Exit: all six skills live; legacy `answerer.py` and `output_classifier.py` deleted; eval accuracy at or above Phase 2 baseline.

### Phase 4 — Fallbacks, Verifier, Latency (§§8, 9)

Goal: robustness + speed.

- Verifier subagent lands with full decision matrix (§8.1).
- Streaming semantics: tokens stream immediately, Verifier runs in parallel, redo/block events handled by the UI.
- Redis caches (§9.2) turned on; rule-first router bypasses Planner LLM for ~80% of queries.
- Degradation policy (§9.4) wired into orchestrator.
- Circuit breaker (§8.3) live.

Exit: p95 end-to-end ≤ 2.0s; hallucination_rate ≤ 2%; safety_coverage = 100%; clarification_on_ambiguous ≥ 80%.

### Phase 5 — Eval loop + Trust UX (§§10, 11)

Goal: continuous improvement + user trust.

- `eval_runs` table + weekly automated dashboard.
- Failure-report flow live; 👎 feeds dataset.
- Frontend: citations, PageViewer with highlighted region, confidence badges, ClarificationCard, thinking trail toggle, calculator/configurator artifact cards with "Show source" links.
- Feature flag flipped on by default; legacy path deleted.
- All prompt + data files versioned; reproducibility tests pass.

Exit: all metrics at §10.1 targets; legacy code removed; user-facing trust surface shipped.

---

## 13. Data & storage changes

| Change | Why |
|---|---|
| New Postgres table `tables` (table_id, document_id, page, table_type, caption, source_region, version) | Structured tables from §5.2 |
| New Postgres table `table_rows` (row_id, table_id, row_index, problem, causes, solutions, headers, kv_pairs) | Row-level chunks for troubleshooting / settings |
| `chunks.chunk_type` extended with `table_troubleshooting`, `table_spec`, `warning` | New chunk types |
| `session_queries.plan_json` (JSONB) | Persist Plan |
| `session_queries.evidence_ids[]` (JSONB) | Persist retrieval output |
| `session_queries.verification_json` (JSONB) | Persist Verifier verdict |
| `session_queries.prompt_versions_json` (JSONB) | Reproducibility |
| `session_queries.data_versions_json` (JSONB) | Reproducibility |
| New table `tool_calls` (id, query_id, tool, args, result_summary, duration_ms, status) | Thinking trail + observability |
| New table `eval_runs` (id, run_at, dataset_version, metrics_json) | Weekly scores |
| New table `failure_reports` (id, query_id, user_comment, suggested_page, status) | 👎 feedback pipeline |
| Redis namespaces: `intent_cache`, `retrieval_cache`, `rerank_cache`, `verdict_cache` | §9.2 |
| New folder `data/` under repo root; committed JSON files | §6.1 |
| No change to `documents`, `pages`, `sections`, `jobs`, `assets`, Weaviate schema (only new chunk_type values) | Ingestion untouched at the storage level |

---

## 14. Risks & rollback

| Risk | Mitigation |
|---|---|
| Retrieval changes break existing answers | Phase 1 ships behind flag `RETRIEVAL_V2`; A/B comparison on eval set before default-on |
| Data layer curation lags manual coverage | Every `not_in_data` miss logs to `failure_reports`; weekly triage prioritizes data gaps |
| Latency grows despite budget | Degradation policy (§9.4) auto-strips expensive stages; `p95_latency` gate on every PR |
| Verifier blocks good answers | `redo_with_hint` preferred over `block`; `block` restricted to safety category; false-block rate tracked weekly |
| Skill drift | Skills are markdown, versioned, house-style prepended; prompt changes require eval pass |
| Rule-router misclassifies | LLM fallback always available; rule hits logged so the weekly loop can tune them |
| Cross-encoder too slow | Degradation policy drops it; local quantized model used to stay in budget |
| Frontend SSE changes break old tabs | Events are additive; unknown types ignored |
| Data JSON tampering | Files versioned; every row has `source_page`; curator gate prevents unreviewed writes |
| Orchestrator bug | Feature flag reverts to legacy path per-request |

---

## 15. Final layout (post-Phase 5)

```
app/
  agents/
    orchestrator.py
    planner.py
    retrieval_agent.py
    output_agent.py
    responder.py
    verifier_agent.py
  tools/
    retrieve_chunks.py
    retrieve_images.py
    read_table.py
    retrieve_troubleshooting.py
    run_calculator.py
    run_configurator.py
    generate_flowchart.py
    generate_diagram.py
    ask_clarification.py
    cite_sources.py
  skills/
    troubleshooting.md
    setup.md
    safety.md
    duty_cycle.md
    image_explainer.md
    general.md
    _house_style.md
  schemas/
    agent.py          ← Plan, Evidence, Response, Verification, FinalEvent
    query.py          ← existing, extended
    ...
  services/
    retrieval/
      hybrid.py
      semantic.py
      lexical.py
      rerank.py       ← new (BGE-reranker-v2-m3)
      expand.py       ← new (query expansion)
    ingestion/
      chunker.py              ← extended chunk types
      page_structurer.py      ← emits structured tables
      table_extractor.py      ← new
      ...unchanged...
    context_builder.py        ← slimmed formatter
    job_runner.py             ← unchanged
  routers/
    sessions.py               ← stream endpoint calls orchestrator
    documents.py, pipeline.py, jobs.py, health.py ← unchanged
  models/schema.py            ← new tables
  main.py, config.py, database.py
data/
  welding_settings.json
  duty_cycle_curves.json
  polarity_matrix.json
  safety_notices.json
  troubleshooting_index.json
  synonyms.json
eval/
  dataset.json
  run_eval.py
  dashboards/
web/
  components/
    artifacts/
      MermaidArtifact.tsx
      ReactArtifact.tsx
      CardArtifact.tsx
      ImageArtifact.tsx
      CalculatorArtifact.tsx     ← new
      ConfiguratorArtifact.tsx   ← new
      ClarificationCard.tsx      ← new
    sources/
      SourcePanel.tsx
      SourceCard.tsx
      PageViewer.tsx             ← new (highlighted region)
    conversation/
      ConversationThread.tsx
      ThinkingTrail.tsx          ← new (toggleable)
      ConfidenceBadge.tsx        ← new
      ...
  hooks/
    use-query-stream.ts          ← extended event schema
```

---

## 16. The key rule (unchanged)

> Do not let the LLM directly generate technical guidance from memory.
> Instead: **retrieve evidence → look up deterministic data → classify intent → choose output mode → generate structured response → verify against source → render with citations.**

Every section in this plan exists to enforce that single rule on the query path.

# Retrieval health audit — v1 Phase D.1 (W-2)

**Scope.** Classify every retrieval failure in the current pipeline into one of five root-cause buckets so the next fix step targets one bucket rather than tuning in all five directions at once.

**Output.** This document is the deliverable. No production code changes in this step.

**Pipeline under audit.**

```
question
  └─► planner.plan_query
        └─► ToolCall(tool="retrieve_chunks", …)
              └─► retrieval_agent.gather_evidence(plan, document_id, top_k, char_budget)
                    └─► services.retrieval.hybrid.retrieve
                          ├─► services.retrieval.semantic.search      (Weaviate + embedder)
                          ├─► services.retrieval.lexical.search       (Postgres ts_rank_cd)
                          └─► rrf_merge(semantic_hits, lexical_hits)   (_RRF_K = 60)
                    └─► (optional) services.retrieval.rerank.rerank
                    └─► services.retrieval.expand.expand               (neighbor chunks)
                    └─► Evidence(chunks, data_hits, was_truncated)
                              └─► Evidence.is_thin(min_chunks=3, min_rrf=0.05)
```

**Thin gate.** `Evidence.is_thin()` is `True` when `< 3 chunks with rrf_score ≥ 0.05` **and** `data_hits == []`. Thin = clarify short-circuit in the orchestrator.

---

## 1. Failure buckets

Every observed "0 chunks / always general / retrieval insufficient" turn lands in exactly one bucket.

> **Status update (Phase X-7):** The onboarding cluster (first-time /
> brand-new / unbox queries) that fell into B-1 via fallback routing
> is now **closed** by the `setup.first_time` rule (X-2) + widened
> `setup.flowchart` paraphrases (X-3).  The `fallback_clarify_rate`
> eval metric (X-7, target ≤ 5%) catches reintroductions before
> shipping.  See `docs/web-refactor-plan-v4.md §17.7`.

### B-1 — Scope missing

**Signature.** `document_id` on the turn is `None`, empty, or points at a document with no version row. Retrieval runs against an implicit-all scope or against a nonexistent doc.

**Diagnose from `turn.trace` (W-1).**
- No direct field today — needs one added later.
- Interim proxy: `retrieval.chunks == 0` **and** `retrieval.data_hits == 0` **and** (from logs) `_get_version_id` returned `None`.

**Verify offline.**
- In Postgres: `SELECT COUNT(*) FROM document_versions WHERE document_id = '<id>';` — zero rows = the document was never ingested, scope is pointing at an id that doesn't exist.
- In the gateway layer: check whether `POST /api/sessions/:id/query_stream` propagates the user-selected document_id. If missing, the bug is at the HTTP boundary.

**Owning module.** `app/routers/sessions.py` (or wherever query_stream is routed) + the frontend session store.

**Fix shape.** Validation at the boundary: reject / prompt-for-document when the scope is missing. Never fall through to a retrieval call that can't succeed.

### B-2 — Embedder broken

**Signature.** Embeddings are all-zero vectors or NaN, Weaviate returns zero semantic hits even when content exists for the scope.

**Diagnose from `turn.trace`.**
- `retrieval.chunks == 0` persistently across many different queries that share a working scope.
- Lexical path (if exposed in logs) returns hits but semantic returns none.

**Verify offline.**
- Call `app.services.embeddings.embedder.get_model().embed_query("duty cycle")` in a one-shot script. Inspect the vector: non-zero magnitude, reasonable variance across dimensions. All-zero or constant = broken model init.
- Check the embedder's model id / loader path. If the model file is missing, `get_model()` may be stubbed to a zero-vector fallback (the test stub) even in prod.

**Owning module.** `app/services/embeddings/embedder.py`.

**Fix shape.** Wire the real model; add a startup self-check that embeds a canary query and asserts non-trivial output. Don't tune thresholds to paper over this.

### B-3 — Index empty

**Signature.** Ingestion for the scoped document never completed — Weaviate has no chunks for this `document_version_id` and Postgres `chunks` table is empty or partial.

**Diagnose from `turn.trace`.**
- `retrieval.chunks == 0` **and** `retrieval.data_hits == 0` **and** B-1 / B-2 ruled out.

**Verify offline.**
- Raw Weaviate count query against the collection filtered by the scope's `document_version_id`.
- Postgres: `SELECT COUNT(*) FROM chunks WHERE document_version_id = '<version>';`
- Check the ingestion job status: `SELECT status, error FROM jobs WHERE document_id = '<id>' ORDER BY created_at DESC LIMIT 5;`. A failed or stuck job = ingestion never produced chunks.

**Owning module.** `app/services/ingestion/*` — chunking, embedding, and orchestrator stages.

**Fix shape.** Fix the underlying ingestion failure (look at job.error). Add a "document readiness" check in the session router — refuse to accept queries for a scope that has no completed chunks.

### B-4 — Fusion broken

**Signature.** One of semantic / lexical returns hits, the other doesn't, and the RRF merge drops the working side.

**Diagnose from `turn.trace`.**
- `retrieval.chunks > 0` but all chunks have `rrf_score` around `1/(60+1) ≈ 0.0164` (single-system contribution only) — consistent with lexical or semantic alone, not both.
- Looking at `RetrievalResult.semantic_rank` vs `lexical_rank` in the event_log: one is always `None`.

**Verify offline.**
- Call `semantic.search(query=..., document_id=...)` and `lexical.search(...)` in isolation. Inspect hit counts separately.
- If one path is returning hits but the merged result only reflects the other path, inspect `rrf_merge` for a dispatch bug (e.g. chunk_id mismatch between the two stores).

**Owning module.** `app/services/retrieval/semantic.py` / `lexical.py` / `hybrid.py::rrf_merge`.

**Fix shape.** Log both hit counts per turn (new structured log line); add an integration test that asserts hybrid returns ≥ the max of the two component counts.

### B-5 — Thresholds too tight

**Signature.** Retrieval returns chunks, but all of them have `rrf_score < 0.05` → `is_thin()` fires → clarify.

**Diagnose from `turn.trace`.**
- `retrieval.chunks > 0` **and** `retrieval.thin == true`.
- Pages list non-empty but answers still clarify.

**Verify offline.**
- Log the `rrf_score` distribution for the eval dataset. If the 80th-percentile score on known-good queries is < 0.05, the threshold is wrong for this corpus.
- RRF's theoretical max for a chunk appearing rank-1 in both systems is `2/(60+1) ≈ 0.033`. The default `min_rrf=0.05` is above that theoretical max — **this is almost certainly wrong**. It assumed RRF contributions from >2 systems or a lower `_RRF_K`.

**Owning module.** `app/schemas/agent.py::Evidence.is_thin` default `min_rrf=0.05`.

**Fix shape.** Either drop `min_rrf` to `0.01` (below single-system-rank-10 contribution ≈ `1/70 = 0.0143`) **or** switch the thin gate from score-based to rank-based (top-K ≥ 3 regardless of score). Back the choice with a measurement on the eval set.

> **Suspected high-likelihood finding.** Based on the current `_RRF_K = 60` + `min_rrf = 0.05` combination, B-5 is very likely the dominant bucket. A rank-1 hit in **both** systems scores `2/61 ≈ 0.0328 < 0.05`. A strong hit found in only one system scores `1/61 ≈ 0.0164 < 0.05`. With these constants the `is_thin` gate rejects virtually every turn that isn't a multi-system rank-1 consensus — which is most of them. Validate this with the W-1 trace numbers before committing a fix, but this is where to look first.

---

## 2. Diagnostic checklist (run against real traffic)

Required inputs:
- `logs/turn_trace.jsonl` populated from W-1 across at least 100 queries covering the eval dataset plus any recent real-user traffic.
- Direct read access to the Postgres `document_versions` / `jobs` / `chunks` tables.
- A one-off Python shell with access to the embedder + Weaviate client.

### Step-by-step

1. **Count failing turns.** From the trace file, count turns where `retrieval.chunks == 0 OR retrieval.thin == true`. This is the denominator.
2. **Bucket each failure.**
   - `retrieval.chunks == 0` **and** logs show `_get_version_id → None` → **B-1**.
   - `retrieval.chunks == 0` consistently across valid scopes → **B-2** or **B-3** (disambiguate via steps 3+4).
   - `retrieval.chunks > 0` with `rrf_score` values all `~1/61` → **B-4**.
   - `retrieval.chunks > 0` with `rrf_score` values spread but all `< 0.05` → **B-5**.
3. **Embedder canary.** In a shell: embed three canonical queries ("duty cycle", "torch angle", "wire feed tension"). Inspect magnitude + variance. All-zero or constant = **B-2**.
4. **Weaviate count by scope.** For each failing scope, count chunks in Weaviate filtered to that `document_version_id`. Zero = **B-3**. Non-zero = **B-2** / **B-4** / **B-5**.
5. **Score distribution snapshot.** From the trace file, plot or summarise the distribution of max-per-turn `rrf_score` across all non-zero-chunk turns. If the 80th percentile is below `0.05`, **B-5** is the dominant bucket regardless of what else is failing.

### Output artefacts

- `docs/retrieval-audit-YYYYMMDD.md` — a run-specific file written by whoever runs the audit, containing:
  - Turn count per bucket.
  - Embedder canary output (vector magnitudes).
  - Weaviate chunk counts for the top 10 failing scopes.
  - `rrf_score` percentiles (P50 / P80 / P95) across non-zero-chunk turns.
  - The bucket identified as dominant, with a one-paragraph recommended fix.

This run-specific file becomes the scope of the **next** commit. Don't write two fixes in one merge.

---

## 3. What this audit refuses to do

- **No code changes.** Including no "quick fix" threshold adjustments. Threshold changes are their own commit, backed by measurements from this audit.
- **No speculative tuning.** If the audit reveals B-3 (empty index), the fix is ingestion, not retrieval. Don't tune thresholds to compensate for a missing index.
- **No cross-bucket bundles.** If the audit finds two real buckets, ship two commits.
- **No conclusions from a single failing query.** Patterns require ≥ 10 instances per bucket before acting.

---

## 4. Structural findings (offline, no traffic required)

These are observations derivable from the codebase alone, to seed the traffic-driven audit:

1. **`Evidence.is_thin()` default `min_rrf = 0.05` is suspiciously high relative to `_RRF_K = 60`.** Rank-1 consensus hits score `2/61 ≈ 0.033`. Unless `_RRF_K` was recently bumped from a smaller value, this threshold was likely authored against a different constant and was never re-derived. High-likelihood B-5 contributor.
2. **No structured log line for hit counts from semantic vs. lexical separately.** A fusion bug (B-4) is hard to spot without it. W-1's trace covers merged chunks; add a follow-up field when W-2 findings justify.
3. **No startup embedder self-check.** A zero-vector embedder (B-2) fails silently — every turn returns empty semantic hits. A 10-line canary at app boot would convert this from "silent data bug" to "service refuses to start."
4. **Document-readiness is not enforced at the query boundary.** B-1 / B-3 failures currently produce user-visible "clarify" responses instead of "this document isn't searchable yet" notices. The session router should gate queries on `document_versions.status = 'ready'` (or equivalent).

None of these are fixes yet — they are the next commits' *candidate scopes*.

---

## 5. Recommended next step (post-audit)

After running §2 against real traffic, the next commit targets the **single dominant bucket** identified. Most likely candidates given the structural findings:

| If dominant bucket is … | Next commit's scope |
|---|---|
| B-5 (threshold) | Change `Evidence.is_thin` defaults; add a test asserting eval-set `thin_rate` ≤ 5%. |
| B-1 or B-3 (scope / index) | Add document-readiness gate at session router; surface specific error copy on the frontend. |
| B-2 (embedder) | Startup self-check; fix model-init path; assert non-zero vectors in an integration test. |
| B-4 (fusion) | Add per-system hit-count log line; add integration test pinning the merge behaviour. |

Whichever is picked, the fix is *one* commit. W-3 then continues as planned.

# Phase 1 — Retrieval Foundation — Handoff Notes

Branch: `refactor/agent-v2`
Status: **Phase 1 code complete, behind feature flags (disabled by default).** All unit tests pass in the sandbox smoke harness; you'll need to run `pytest` on your Mac to confirm.

---

## What's in this phase

Reference: `docs/agent-refactor-plan.md` §5 (retrieval foundation) and §12 Phase 1.

### New files

| Path | Purpose |
|---|---|
| `data/synonyms.json` | Curated welding-domain synonym table for query expansion |
| `app/services/retrieval/types.py` | Shared `RetrievalResult` dataclass (no DB/model imports) |
| `app/services/retrieval/expand.py` | Query expansion with fan-out cap, phrase-level matching |
| `app/services/retrieval/rerank.py` | BGE-reranker-v2-m3 cross-encoder with lazy singleton + score fusion |
| `app/services/ingestion/page_structurer_schema.py` | Pure schema + parsers (no anthropic dep) |
| `eval/__init__.py`, `eval/recall.py` | Recall@k metric + CLI against the bundled eval dataset |
| `tests/conftest.py` | Pytest fixtures + integration-test skip marker |
| `tests/retrieval/test_expand.py` | 17 tests for query expansion |
| `tests/retrieval/test_rerank.py` | 14 tests for reranker (all use fake scorer) |
| `tests/retrieval/test_hybrid_v2.py` | 11 tests for V2 dispatcher (mocked DB/embedder) |
| `tests/ingestion/test_chunker.py` | 17 tests for chunker incl. new chunk types |
| `tests/ingestion/test_page_structurer_schema.py` | 22 tests for schema parsers |
| `tests/test_eval_recall.py` | 11 tests for recall metric |

### Modified files

| Path | Change |
|---|---|
| `app/config.py` | Added `RETRIEVAL_V2_ENABLED`, `EXPANSION_ENABLED`, `EXPANSION_MAX`, `RERANK_ENABLED`, `RERANK_TOP_N` flags (all default False) |
| `app/services/retrieval/hybrid.py` | V2 path: expansion fan-out → RRF-per-variant → dedup → optional rerank. Imports `RetrievalResult` from the new `types.py`. Legacy path preserved when flags off. |
| `app/services/ingestion/chunker.py` | New chunk types: `table_troubleshooting`, `table_spec`, `warning`. Legacy `table` chunk suppressed when the new `tables[]` is populated. |
| `app/services/ingestion/page_structurer.py` | Prompt + schema extended with `tables[]`, `table_rows[]`, `warnings[]`. Pure logic extracted to `page_structurer_schema.py` so tests don't need anthropic. |
| `app/services/ingestion/structuring_orchestrator.py` | Markdown renderer now emits v2 tables / troubleshooting rows / warnings |
| `pyproject.toml` | Added `[dependency-groups].dev = pytest, pytest-mock` and `[tool.pytest.ini_options]` |

---

## How the V2 retrieval path works

```
retrieve(query, doc_id, use_v2=True)
        │
        ▼
  _v2_hybrid
        │
        ├─ expand_query(query) → variants[]           (if EXPANSION_ENABLED)
        │       original + up to EXPANSION_MAX-1 synonym substitutions
        │
        ├─ for each variant:
        │       semantic search ∥ lexical search   (existing code)
        │       RRF merge
        │
        ├─ dedup across variants (keep best RRF per chunk_id)
        │
        ├─ rerank(top rerank_top_n) with BGE cross-encoder  (if RERANK_ENABLED)
        │       fused_score = 0.7 * cross_encoder + 0.3 * rrf_norm
        │
        └─ return top_k
```

**Zero behavior change** when `RETRIEVAL_V2_ENABLED=0` — the legacy single-query + RRF + no-rerank path runs exactly as before.

---

## Enable and test on your Mac

### 1. Commit this work (sandbox can't — stale lock on the macOS mount)

```bash
cd /Users/laxmankc/...prox-challenge
git status                                   # should show everything on refactor/agent-v2
git add docs/agent-refactor-plan.md docs/PHASE1_HANDOFF.md
git add data/synonyms.json
git add app/services/retrieval/types.py app/services/retrieval/expand.py app/services/retrieval/rerank.py app/services/retrieval/hybrid.py
git add app/services/ingestion/page_structurer_schema.py app/services/ingestion/page_structurer.py app/services/ingestion/chunker.py app/services/ingestion/structuring_orchestrator.py
git add app/config.py pyproject.toml
git add eval/__init__.py eval/recall.py
git add tests/
git commit -m "Phase 1 retrieval foundation: chunking v2 + query expansion + cross-encoder rerank"
```

### 2. Install pytest and run the suite

```bash
uv sync --dev                                # picks up the new [dependency-groups].dev block
uv run pytest                                 # expected: all green, zero integration tests run
```

### 3. Enable V2 and check behavior

```bash
# .env or shell env
RETRIEVAL_V2_ENABLED=1
EXPANSION_ENABLED=1
RERANK_ENABLED=1         # triggers a ~568MB model download on first request
```

First request after enabling rerank will spend ~1s loading the BGE model. Subsequent requests hit the cached singleton.

### 4. Run the retrieval recall eval (requires Postgres + Weaviate + an ingested document)

```bash
# Baseline (V1)
uv run python -m eval.recall --document-id <doc-uuid>

# V2 with expansion
uv run python -m eval.recall --document-id <doc-uuid> --use-v2

# V2 with expansion + rerank
uv run python -m eval.recall --document-id <doc-uuid> --use-v2 --rerank
```

Output is a summary line + per-category + per-modality breakdown + list of missed question IDs.

**Exit criterion for Phase 1** (from §12): `recall@10 ≥ 0.85` on the labeled dataset with V2 enabled. Compare the three runs above — V2 with rerank should move recall up, not down, without a significant latency hit.

---

## Known caveats & follow-ups

1. **Eval is page-level, not chunk-level.** The bundled `omnipro220_eval_dataset.json` only labels questions with `pages[]` — there are no gold `chunk_ids[]` yet. `hit_at_k` uses "any retrieved chunk on an expected page." Phase 5 §10.2 of the refactor plan calls for adding `expected_chunk_ids[]` to the dataset.

2. **BGE reranker model download.** First request with `RERANK_ENABLED=1` downloads `BAAI/bge-reranker-v2-m3` (~568 MB) into `~/.cache/huggingface/`. If that's blocked, set `RERANK_ENABLED=0` — retrieval degrades gracefully to expansion-only.

3. **Existing ingested documents don't have v2 fields yet.** The new chunk types (`table_troubleshooting`, `table_spec`, `warning`) only get created by re-running Phase 2 (`structuring_orchestrator`) under the updated page-structurer prompt. To promote existing docs, use the "Re-index" button in `DocumentChips` or `POST /documents/{id}/reset`. The chunker's legacy fallback (§5.7 of the plan) means old pages still produce the old `table` chunks cleanly — so nothing breaks during the migration.

4. **The stale `.git/index.lock` file.** Caused by an earlier `git checkout -b` in the sandbox. Delete it from your Mac with `rm .git/index.lock`. The branch `refactor/agent-v2` was created cleanly before the lock issue — `git branch --show-current` will confirm.

5. **No integration tests yet.** All 92 new unit tests are pure-Python with mocked stores. An integration test tier against a real Postgres + Weaviate + BGE-M3 is a Phase-2 follow-up.

---

## Next phase

Per the refactor plan §12 Phase 2: **deterministic data layer + calculator/configurator tools.** Goal: every numeric answer cites a row in `data/welding_settings.json` or `data/duty_cycle_curves.json` — no LLM-invented values. The retrieval foundation from this phase makes that layer practical because the Planner (coming in Phase 3) can now reliably ask `retrieve_troubleshooting` and `retrieve_chunks` as distinct tools.

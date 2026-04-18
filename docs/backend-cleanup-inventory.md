# Backend cleanup inventory — Phase 0

Audit run 2026-04-17 against the tree at HEAD of `refactor/web-v2`.

Every row below is a decision: keep / move / delete, with evidence.
Later cleanup phases must not touch anything not listed here.

## Repo-root clutter (Phase 1)

| Path | Decision | Reason |
|---|---|---|
| `product.webp`, `product-inside.webp` | **move →** `docs/images/` | Marketing screenshots, not source |
| `progress.md` (602 lines) | **move →** `docs/archive/progress.md` | Rolling notes, not live doc |
| `files/*.pdf` | **keep in place** | Challenge source material (called out in README); not test fixtures |

## Dead backend endpoint (Phase 2)

| Path | Callers | Decision |
|---|---|---|
| `app/routers/sessions.py::query_session` (line 345, `POST /sessions/:id/query`) | Only `gateway/routers/query.py` (also dead) | **delete handler** (~235 lines, 345–580) |

Cascade from the `/query` handler deletion — these modules are imported **only** from inside that handler:

| Module | Non-legacy callers | Decision |
|---|---|---|
| `app/services/answerer.py` | 0 | **delete** |
| `app/services/context_builder.py` | 2 admin routes in `documents.py` (`/context`, `/search`) + `answerer`/`artifact_generator` (themselves dead) | **delete** *(after docs.py admin route deletions below)* |
| `app/services/artifact_generator.py` | 0 outside legacy handler | **delete** |
| `app/services/output_classifier.py` | 1 in `agents/output_agent.py` (imports `classify_output_type`) — **verify this is active** | **verify, then delete or keep** |

## Admin/debug endpoints with 0 UI callers (Phase 2)

From `app/routers/documents.py` — the gateway pipeline orchestrator triggers `process`, `structure`, `reconstruct`, `chunk`, `embed`; the UI uses `process`, `reset`, `pages`. Everything else has zero callers.

| Endpoint | Line | UI refs | Gateway refs | Decision |
|---|---|---|---|---|
| `GET /documents/:id/sections` | 193 | 0 | 0 | **delete** |
| `GET /documents/:id/chunks` | 293 | 0 | 0 | **delete** |
| `GET /documents/:id/search` | 417 | 0 | 0 | **delete** |
| `POST /documents/:id/link-sections` | 483 | 0 | 0 | **delete** |
| `GET /documents/:id/integrity` | 566 | 0 | 0 | **delete** |
| `GET /documents/:id/hierarchy` | 589 | 0 | 0 | **delete** |
| `GET /documents/:id/context` | 605 | 0 | 0 | **delete** |

Cascade — `app/services/storage_layer.py` is imported only by the three deleted routes (`link-sections`, `integrity`, `hierarchy`):

| Module | Callers after cascade | Decision |
|---|---|---|
| `app/services/storage_layer.py` | 0 | **delete** |

## Gateway simplification (Phase 3)

| Path | Behavior | Decision |
|---|---|---|
| `gateway/routers/query.py` | Forwards `POST /api/sessions/:id/query` → backend `/sessions/:id/query/stream` (both dead) | **delete file + include in `gateway/main.py`** |
| `gateway/routers/sessions.py::list_sessions` | Plain forward, 0 enrichment | **delete route** — catch-all handles it |
| `gateway/routers/sessions.py::get_latest_session` | Plain forward | **delete route** |
| `gateway/routers/sessions.py::list_documents` (3 s cache) | Plain forward + tiny cache | **delete route** — cache value is marginal, catch-all handles it |
| `gateway/routers/sessions.py::create_session` | Forward + sessions-list cache invalidation | **keep** only if the list cache survives; if `list_sessions` is deleted, the cache invalidation has nothing to invalidate — **delete route** |
| `gateway/routers/sessions.py::get_session` | Parallel fan-out + 5 s cache | **keep** — only real enrichment in the file |
| `gateway/routers/pipeline.py` (upload + process_stream) | Multipart validation + SSE | **keep** |
| `gateway/routers/health.py` | Explicit 503 on backend-down | **keep** |
| `gateway/routers/proxy.py` | Catch-all + normalization | **keep** |

Post-Phase-3, `gateway/routers/sessions.py` shrinks to just `get_session`. File might be mergeable into `proxy.py` helpers but keeping as a thin file is clearer.

## Docs triage (Phase 5)

**Keep (live system docs):**
- `api-contract.md`
- `dev-run.md`
- `architecture.md` *(verify still accurate — re-read before keeping)*
- `tech_stack.md`
- `postman/`
- `backend-cleanup-inventory.md` (this file)
- `omnipro220_eval_dataset_v2.json` (live eval dataset)

**Archive → `docs/archive/`:**
- `PHASE1_HANDOFF.md` … `PHASE5_HANDOFF.md` (5 files)
- `WEB_PHASE1_2_HANDOFF.md` … `WEB_PHASE7_HANDOFF.md` (6 files)
- `agent-refactor-plan.md`
- `web-refactor-plan.md`
- `api-gateway-plan.md`
- `image-extraction-refactor.md`
- `development_phases.md`
- `phase0_owner_manual_map.md`
- `plan.md`
- `e2e-test-plan.md` *(unless actively referenced)*
- ~~`omnipro220_eval_dataset.json` (v1)~~ — **kept**: still read as the base by `eval/recall.py`, `eval/augment_dataset.py`, and `tools/seed_data_audit.py`. v2 is a labeled *superset* produced by augmenting v1.

**Verify / probably delete:**
- `frontend-refactor-plan.md` — likely duplicate of `web-refactor-plan.md`; diff and keep one
- `requirements.md`, `specs.md` — if superseded by `api-contract.md` + `architecture.md`

**New:** `docs/README.md` pointing contributors at the three load-bearing files.

## Eval & tools (Phase 6)

| Path | Status | Decision |
|---|---|---|
| `eval/recall.py` | Standing retrieval eval harness | **keep** |
| `eval/phase5_runner.py` | One-shot runner for the Phase-5 eval | **move →** `eval/archive/` |
| `eval/augment_dataset.py` | One-shot dataset augmenter (produced v2 dataset) | **move →** `eval/archive/` |
| `tools/seed_data_audit.py` | Seed-JSON audit script | **keep** if re-runnable; **delete** if one-shot |

## Dependencies with zero imports (Phase 8)

Verified with `grep -rn "^(from|import) $dep"` across `app/ gateway/ eval/ tools/ tests/`:

| Dep (pyproject) | Import count | Decision |
|---|---|---|
| `unstructured` | 0 | **remove from `pyproject.toml`** |
| `unstructured-inference` | 0 | **remove** *(transitive of `unstructured`, goes with it)* |
| `llama-cloud` | 0 | **remove** |
| `pi-heif` | 0 | **remove** |
| ~~`sentence-transformers`~~ | ~~0~~ **3 (lazy)** | **restored** — lazy imports inside `app/services/embeddings/embedder.py` (BGE-M3) and `app/services/retrieval/rerank.py` (CrossEncoder). The initial grep anchored on `^import` missed indented imports inside functions. Found via live end-to-end test when the embed phase failed. Weaviate's `text2vec-model2vec` serves *retrieval* embeddings; this dep serves the *ingestion* embedder + optional reranker. |

Keep confirmed: `anthropic`, `fastapi`, `uvicorn`, `python-multipart`, `psycopg[binary]`, `redis`, `pdfplumber`, `ruff`, `weaviate-client`, `pdf2image`, `pymupdf`.

## Tests that will get orphaned (Phase 7)

| Test file | Reason |
|---|---|
| `tests/agents/test_shim.py`, `test_shim_phase4.py` | `shim.py` stays — **keep tests** |
| Tests for `answerer`, `context_builder`, `artifact_generator`, `output_classifier` | Modules deleted — **delete tests** (audit by filename after Phase 2) |
| Tests for deleted `documents.py` admin routes | Delete if any exist — audit in Phase 7 |
| `tests/test_failure_reports.py` (2 failing) | **Investigate first** — may be a real bug, not a cleanup target |

## Risk table

| Deletion | Risk | Mitigation |
|---|---|---|
| `/query` handler | Hidden caller somewhere | grep all of `web/` + `tests/` for `/sessions/[^/]*/query` (not matching `_stream`); confirmed 0 non-stream callers |
| `documents.py` admin endpoints | Someone uses `curl` for debugging | Offer `_admin.py` variant behind `ADMIN_ROUTES_ENABLED=1` env flag if any turn out to be actively used |
| `context_builder.py` | Used by `documents.py::context` (being deleted) and `answerer`/`artifact_generator` (being deleted) | Chain delete in order: routes first, then modules |
| Pyproject deps | Transitive dep we missed | `uv sync` and re-run full test suite after each removal |
| Doc archive moves | Links break in surviving docs | `git grep` for each archived filename before moving; update references |

## Execution order (authoritative)

1. **Phase 1** repo-root moves — mechanical, low risk
2. **Phase 2a** delete `/query` handler + legacy services (`answerer`, `artifact_generator`, `context_builder`, `output_classifier`, `storage_layer`)
3. **Phase 2b** delete admin endpoints in `documents.py`
4. **Phase 3** simplify gateway routers (delete `query.py`, trim `sessions.py`)
5. **Phase 5** docs triage (move to archive)
6. **Phase 6** eval/tools archive
7. **Phase 7** delete orphaned tests
8. **Phase 8** remove dead deps
9. **Phase 9** final verification

Each phase: run `pytest` + `npx jest` + `tsc --noEmit` green before committing. Commit once per phase.

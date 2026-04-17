# API Gateway Plan

## Architecture Overview

```
Browser (3000) → Gateway (8080) → Backend (8000)
```

The gateway is a **Backend-for-Frontend (BFF)** layer sitting between the Next.js frontend and the FastAPI backend. It owns:

- **Auth** — API key enforcement (header `X-API-Key`)
- **Pipeline Orchestration** — chains 5 phase calls into a single SSE stream
- **Session Facade** — fans out multi-fetch calls, returns enriched response
- **Error Normalisation** — maps any backend status to `{ error: { code, message } }`
- **TTL Cache** — avoids redundant reads for session/document lookups

---

## Step 1 — Scaffold & Health Passthrough

### Goal
Create the `gateway/` service. It starts cleanly, proxies `GET /health`, and returns structured errors.

### Structure
```
gateway/
  main.py          # FastAPI app with lifespan and CORS
  config.py        # env-vars: BACKEND_URL, GATEWAY_PORT, API_KEY_SECRET
  routers/
    health.py      # GET /api/health → proxies to :8000/health
  requirements.txt
```

### Verification Tests
| # | Test | Pass Criteria |
|---|------|---------------|
| 1.1 | `uvicorn gateway.main:app --port 8080` starts without error | Process listening on 8080 |
| 1.2 | `GET http://localhost:8080/api/health` with backend running | Returns 200 + backend JSON body |
| 1.3 | Same request with backend **down** | Returns `{ "error": { "code": "backend_unavailable", "message": "..." } }` with 503 |
| 1.4 | CORS preflight `OPTIONS /api/health` with `Origin: http://localhost:3000` | `Access-Control-Allow-Origin: http://localhost:3000` in response |
| 1.5 | `GET /unknown-path` | Returns `{ "error": { "code": "not_found", "message": "..." } }` with 404 |
| 1.6 | Log line emitted to stdout | JSON structured log with `method`, `path`, `status`, `duration_ms` |

---

## Step 2 — Auth Middleware

### Goal
All routes (except `/api/health`) require `X-API-Key` header matching `API_KEY_SECRET` env var.

### Verification Tests
| # | Test | Pass Criteria |
|---|------|---------------|
| 2.1 | `GET /api/sessions` without header | 401 `{ "error": { "code": "missing_api_key" } }` |
| 2.2 | `GET /api/sessions` with wrong key | 401 `{ "error": { "code": "invalid_api_key" } }` |
| 2.3 | `GET /api/sessions` with correct key | Proxied to backend (200 or whatever backend returns) |
| 2.4 | `GET /api/health` without any key | 200 — health is public |
| 2.5 | Auth disabled when `API_KEY_SECRET` env var is unset | All requests pass through (dev-mode) |
| 2.6 | Key with extra whitespace ` secret ` | Trimmed, accepted if matches |
| 2.7 | Timing-safe comparison used (no timing oracle) | Compare via `hmac.compare_digest` |
| 2.8 | 100 req/s valid key burst | No degradation (middleware <1 ms overhead) |
| 2.9 | Middleware order: auth before logging | 401 responses still logged |
| 2.10 | Key rotation (restart with new key) | Old key rejected immediately |

---

## Step 3 — Sessions & Documents Facade

### Goal
Replace the two-call pattern (`GET /sessions/:id` + `GET /sessions/:id/documents`) with a single enriched `GET /api/sessions/:id` response.

### New Response Shape
```json
{
  "session_id": "...",
  "display_name": "...",
  "created_at": "...",
  "updated_at": "...",
  "document_count": 2,
  "documents": [
    { "document_id": "...", "filename": "...", "status": "embedded", "created_at": "..." }
  ]
}
```

### Verification Tests
| # | Test | Pass Criteria |
|---|------|---------------|
| 3.1 | `GET /api/sessions/:id` — session with 2 docs | Returns merged shape, `document_count: 2`, `documents` array length 2 |
| 3.2 | `GET /api/sessions/:id` — session with 0 docs | `document_count: 0`, `documents: []` |
| 3.3 | `GET /api/sessions/:id` — non-existent id | 404 `{ "error": { "code": "not_found" } }` |
| 3.4 | Both fan-out requests fire in parallel (not sequential) | Wall time ≈ max(t1, t2), not t1+t2 |
| 3.5 | Backend returns 500 for documents sub-call | Gateway returns 502 with normalised error |
| 3.6 | `GET /api/sessions` list | Proxied as-is (no fan-out needed) |
| 3.7 | `POST /api/sessions` | Proxied as-is |
| 3.8 | Response cached for 5 s | Second call within 5 s returns same data without hitting backend |
| 3.9 | Cache invalidated on `POST /api/sessions/:id/documents` | Next `GET` hits backend fresh |

---

## Step 4 — Pipeline Orchestrator (Upload + Process SSE)

### Goal
Replace the 5-step frontend loop with a single gateway endpoint that accepts a file upload, calls the backend sequentially through all 5 phases, and streams progress as SSE events.

### SSE Event Schema
```
event: phase_start
data: { "phase": "process", "phase_index": 0, "total_phases": 5 }

event: phase_progress
data: { "phase": "process", "status": "running", "progress": 0.4 }

event: phase_done
data: { "phase": "process", "document_id": "...", "status": "structured" }

event: pipeline_done
data: { "document_id": "...", "final_status": "embedded" }

event: pipeline_error
data: { "phase": "chunk", "error": "..." }
```

### Phases in Order
1. `POST /documents/:id/process`
2. `POST /documents/:id/structure`
3. `POST /documents/:id/reconstruct`
4. `POST /documents/:id/chunk`
5. `POST /documents/:id/embed`

### Verification Tests
| # | Test | Pass Criteria |
|---|------|---------------|
| 4.1 | `POST /api/sessions/:id/documents` with valid PDF | Returns `document_id`, HTTP 202 |
| 4.2 | `GET /api/sessions/:id/documents/:doc_id/process-stream` | SSE stream opens (200, `text/event-stream`) |
| 4.3 | All 5 `phase_start` events received | In order: process → structure → reconstruct → chunk → embed |
| 4.4 | All 5 `phase_done` events received | Each has correct `phase` and updated `status` |
| 4.5 | Final `pipeline_done` event received | `final_status: "embedded"` |
| 4.6 | Phase 2 fails (backend 500) | `pipeline_error` event emitted, stream closes cleanly |
| 4.7 | Client disconnects mid-stream | Gateway cancels remaining phase calls, no dangling jobs |
| 4.8 | Already-embedded doc re-processed | Each phase called regardless (idempotent backend) |
| 4.9 | Concurrent pipelines for 2 docs | Both streams independent, no cross-contamination |
| 4.10 | `phase_progress` events forwarded from backend SSE | Real-time progress within a phase |
| 4.11 | Total pipeline time logged | Structured log: `{ "event": "pipeline_complete", "duration_ms": ... }` |
| 4.12 | Upload file size 0 bytes | 400 `{ "error": { "code": "empty_file" } }` before calling backend |
| 4.13 | Upload non-PDF MIME type | 415 `{ "error": { "code": "unsupported_media_type" } }` |
| 4.14 | Backend job hangs >120 s | Gateway times out, emits `pipeline_error`, closes stream |
| 4.15 | Frontend uses gateway endpoint | Verify `lib/api.ts` calls `POST /api/sessions/:id/pipeline` |

---

## Step 5 — Document Status Endpoint

### Goal
`GET /api/sessions/:id/documents` returns all documents with latest job status merged in.

### Verification Tests
| # | Test | Pass Criteria |
|---|------|---------------|
| 5.1 | Session with 3 docs at different statuses | Returns array of 3 with correct `status` per doc |
| 5.2 | Document currently processing | `status: "processing"`, `job_id` present |
| 5.3 | Result cached for 3 s | Second call within 3 s no backend hit |
| 5.4 | Cache busted when pipeline SSE emits `phase_done` | Next poll returns updated status |

---

## Step 6 — Query Proxy with SSE

### Goal
`POST /api/sessions/:id/query` streams the backend query SSE through to the client with error normalisation.

### Verification Tests
| # | Test | Pass Criteria |
|---|------|---------------|
| 6.1 | Valid query with ready docs | SSE stream opens, `chunk` events forwarded |
| 6.2 | `metadata`, `artifact`, `done` events forwarded unchanged | Same payload, no transformation |
| 6.3 | Query to session with no embedded docs | 422 `{ "error": { "code": "no_queryable_documents" } }` |
| 6.4 | Backend returns 500 mid-stream | `error` SSE event emitted, stream closes |
| 6.5 | `document_ids` filter respected | Backend called with correct IDs |
| 6.6 | Concurrent queries same session | Both streams independent |

---

## Step 7 — Cache Layer

### Goal
TTL in-memory cache (or Redis if available) prevents redundant backend reads.

### Cache Policy
| Resource | TTL | Invalidated By |
|----------|-----|----------------|
| `GET /sessions/:id` | 5 s | `POST /sessions/:id/documents`, `PATCH /sessions/:id` |
| `GET /sessions` list | 10 s | `POST /sessions` |
| `GET /sessions/:id/documents` | 3 s | Pipeline `phase_done` event |

### Verification Tests
| # | Test | Pass Criteria |
|---|------|---------------|
| 7.1 | Rapid GET ×10 same session | Backend called once, 9 served from cache |
| 7.2 | After TTL expires | Next call hits backend |
| 7.3 | POST invalidates cache | GET immediately after returns fresh data |
| 7.4 | Cache size bounded | LRU evicts oldest when >500 entries |
| 7.5 | Gateway restart clears cache | In-memory reset, no stale data |

---

## Step 8 — Frontend Update

### Goal
Point all `lib/api.ts` calls at `http://localhost:8080/api/` instead of `http://localhost:8000/`.

### Changes
- `NEXT_PUBLIC_API_URL=http://localhost:8080/api` in `.env.local`
- `uploadSessionDocument` → calls `POST /api/sessions/:id/pipeline` (single call with SSE)
- Remove multi-phase loop (`handleProcess`) from `page.tsx` — replaced by single `handlePipelineStream`
- Add `X-API-Key` header to all requests when `NEXT_PUBLIC_API_KEY` env var is set

### Verification Tests
| # | Test | Pass Criteria |
|---|------|---------------|
| 8.1 | Upload PDF via UI | Single SSE stream shows phase progress in SourcePanel |
| 8.2 | Query after upload | Response streams correctly end-to-end |
| 8.3 | History view loads | Sessions list returned via gateway |
| 8.4 | Wrong API key in env | UI shows auth error toast, not raw 401 |
| 8.5 | Backend down, gateway up | UI shows "Service unavailable" not network error |
| 8.6 | `NEXT_PUBLIC_API_URL` missing | Falls back to `http://localhost:8080/api` |

---

## Implementation Order

```
Step 1 → Step 2 → Step 3 → Step 4 → Step 5 → Step 6 → Step 7 → Step 8
  ↑           ↑         ↑         ↑         ↑         ↑         ↑         ↑
Scaffold   Auth    Sessions  Pipeline  DocStatus  Query    Cache   Frontend
```

Steps 1–3 are independent of the pipeline. Steps 4–6 can be parallelised once Step 3 is done. Step 7 wraps Steps 3–6. Step 8 is last.

---

## Running the Stack

```bash
# Terminal 1 — Backend
uvicorn app.main:app --port 8000

# Terminal 2 — Gateway
uvicorn gateway.main:app --port 8080

# Terminal 3 — Frontend
cd web && npm run dev
```

Environment variables for gateway (`gateway/.env`):
```
BACKEND_URL=http://localhost:8000
GATEWAY_PORT=8080
API_KEY_SECRET=dev-secret
```

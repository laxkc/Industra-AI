# Industra AI API reference

> **Three things to know before anything else:**
>
> 1. **No `{success, data, message}` wrapper.** Successful responses return the payload directly. Only errors are enveloped, as `{error: {code, message}}`.
> 2. **Three SSE endpoints carry the primary UX** (agent answers, job progress, ingestion pipeline). SSE handling is non-negotiable — see §8.
> 3. **Artifacts are a tagged union** on `artifact_type`. `content` is a typed dict for `calculator` / `configurator` / `card`, a string for `diagram` / `flowchart` / `text`. Dispatch, don't stringify — see §9.

---

## Table of contents

```
 0. Up-front callouts
 1. Overview
 2. Quick Start
 3. Base URL & versioning
 4. Authentication
 5. Common rules
 6. Data models
 7. Endpoints (with curl per entry)
 8. SSE guide
 9. Artifact rendering guide
10. State flow diagrams
11. Pagination & filtering
12. Validation rules
13. Error cases
14. Rate limiting
15. Environments
16. Example full flow
17. Frontend file mapping
18. Notes for frontend developers
19. What we include beyond the standard
```

---

## 1. Overview

Industra AI is a multimodal RAG system for the Vulcan OmniPro 220 welder owner's manual. Users upload a PDF, the system runs a 5-phase ingestion pipeline (parse → structure → reconstruct → chunk → embed), and then each query runs through a single responder: hybrid retrieval → one Claude call → a streamed citation-grounded answer — optionally with a typed interactive artifact (diagram, calculator, configurator, card, table).

```
┌────────────┐   :3000                ┌──────────────┐
│  Next.js   │ ─────────────────────▶ │     App      │
│  (browser) │    /api/**  :8000      │   (FastAPI)  │
└────────────┘                        └──────┬───────┘
                                             │
                              ┌──────────────┼──────────────┐
                              ▼              ▼              ▼
                         Postgres:5432  Redis:6379    Weaviate:8080
                                                      + Anthropic API
```

Architectural detail lives in `docs/architecture.md`. Start-up instructions live in `docs/dev-run.md`.

---

## 2. Quick Start

You have 60 seconds. Four terminals → one green query.

**Prereq:** `app` on `:8000`, Postgres / Redis / Weaviate up. See `docs/dev-run.md`.

```bash
# 1. Health
curl -s http://localhost:8000/api/health | jq .status
# → "ok"

# 2. Create a session, capture the id
SID=$(curl -s -X POST http://localhost:8000/api/sessions \
        -H 'Content-Type: application/json' -d '{}' \
      | jq -r .session_id)
echo "session=$SID"

# 3. Upload a PDF, capture the doc id
DID=$(curl -s -X POST http://localhost:8000/api/sessions/$SID/documents \
        -F "file=@files/quick-start-guide.pdf" \
      | jq -r .document_id)
echo "document=$DID"

# 4. Stream the 5-phase ingestion pipeline (SSE — Ctrl-C when you see pipeline_done)
curl -N "http://localhost:8000/api/sessions/$SID/documents/$DID/process-stream"

# 5. Ask a question (SSE — streams plan → evidence → (token or artifact) → done)
curl -N -X POST "http://localhost:8000/api/sessions/$SID/query_stream" \
     -H 'Content-Type: application/json' \
     -d "{\"question\":\"What is the duty cycle at 200A on 240V?\",\"document_ids\":[\"$DID\"],\"limit\":5}"

# 6. Confirm the turn landed in history
curl -s "http://localhost:8000/api/sessions/$SID/queries" | jq '.queries[-1].question'
```

**Prefer a GUI?** Import `docs/postman/industra-ai.postman_collection.json` + `.postman_environment.json`. The Sessions folder runs top-to-bottom with auto-chained IDs.

**Troubleshooting (read-left-to-right):**

| Symptom | Likely cause | Fix |
|---|---|---|
| `curl: (7) Failed to connect` | Services not up | `docs/dev-run.md` boot order |
| `{"error":{"code":"missing_api_key",…}}` | `API_KEY_SECRET` set; curl isn't sending `X-API-Key` | Add `-H "X-API-Key: <secret>"` or unset the env var |
| SSE stream aborts mid-turn | Crash in the SSE producer | Check `app` log for the stack trace |
| `500 Internal Server Error` on a valid-looking UUID | Known quirk: Postgres rejects malformed UUIDs | Use a real UUID (run step 2 first) |
| `/sessions/latest` returns `null` | No sessions exist yet | Create one with step 2 |

---

## 3. Base URL & versioning

| Environment | Base URL | Notes |
|---|---|---|
| Local dev | `http://localhost:8000/api` | Single FastAPI process |
| Staging | — | Not yet provisioned |
| Production | — | Not yet provisioned |

**Versioning: none yet.** Until `/api/v1/**` lands, breaking changes are coordinated via handoff docs. If you see a breaking-change PR, the author must update this file in the same commit (see §19 for the PR-gate rule).

---

## 4. Authentication

One boundary — the app is the single public surface.

| Header | Env var | Set by | Checked by |
|---|---|---|---|
| `X-API-Key: <secret>` | `NEXT_PUBLIC_API_KEY` (frontend) + `API_KEY_SECRET` (app) | Frontend | App `APIKeyMiddleware` |

**Dev mode (default):** `API_KEY_SECRET` unset → middleware is a no-op, all requests pass. Use this for local curl and Postman.

**Prod mode:** set `API_KEY_SECRET`; the frontend must send the same value as `X-API-Key` on every request.

**Exempt path:** `/api/health` — liveness probe works without the key.

There is **no** user-level login, no JWT, no refresh token. Industra AI is single-user today.

---

## 5. Common rules

### Headers you send

| Header | When | Value |
|---|---|---|
| `Content-Type: application/json` | Most POST / PATCH | |
| `Content-Type: multipart/form-data` | Only `POST /sessions/:id/documents` | Let your HTTP library set the boundary |
| `X-API-Key: <secret>` | Always, in prod | From `API_KEY_SECRET` |
| `Accept: text/event-stream` | SSE endpoints | Required so the app serves a streaming response |

### Response format — success

The payload is the object. **No wrapper.** Examples:

- `GET /api/sessions` → `SessionResponse[]`
- `GET /api/sessions/:id` → `SessionResponse`
- `POST /api/sessions/:id/documents` → `DocumentResponse`
- `POST /api/documents/:id/process` → `ProcessResponse`

### Response format — error (universal)

```json
{ "error": { "code": "not_found", "message": "Session not found" } }
```

Guaranteed by `app/middleware.py::register_error_handlers`. The app raises `HTTPException(detail=…)` internally; the handler rewraps it into the canonical envelope before the response is sent.

### Status codes you'll see

| Code | Meaning | Example trigger |
|---|---|---|
| 200 | OK | Any successful GET |
| 201 | Created | `POST /sessions`, `POST /failure-reports` |
| 202 | Accepted (async started) | Pipeline phase triggers (`/process`, `/structure`, …) |
| 204 | No content | `DELETE /sessions/:id` |
| 400 | Bad request | Malformed JSON, empty file |
| 401 | Unauthorized | `X-API-Key` missing/invalid (prod) |
| 404 | Not found | Unknown session / document / report |
| 409 | Conflict | Reset during active processing |
| 415 | Unsupported media type | Upload MIME not in allow-list |
| 422 | Unprocessable entity | Pydantic validation failure |
| 500 | Server error | Backend crash (see §13 for bad-UUID quirk) |
| 503 | Service unavailable | Upstream dependency down (Postgres / Weaviate / Redis / Anthropic) |
| 503 | Backend unavailable | App unreachable |
| 504 | Backend timeout | App took too long |

### Naming + timestamps + IDs

- **Wire format is `snake_case`** (Python convention). The frontend preserves `snake_case` internally — no `camelCase` mapping. 
- **Timestamps** are ISO 8601 UTC with `Z`, e.g. `"2026-04-17T15:01:24.309853Z"`.
- **IDs** are UUID v4 strings. **Known quirk:** passing a non-UUID string (e.g. `"does-not-exist"`) currently returns `500 backend_error` instead of `404 not_found` because Postgres's UUID parser rejects it upstream of the handler. Use valid UUIDs or prepare for 500s.

---

## 6. Data models

All shapes mirror between Python (`app/schemas/*.py`) and TypeScript (`web/lib/types.ts`). Follow the footnoted file for the authoritative definition.

### 6.1 `Session`

*Source: `app/schemas/session.py::SessionResponse`.*

| Field | Type | Required | Notes |
|---|---|---|---|
| `session_id` | string (UUID) | ✓ | |
| `display_name` | string | ✓ | Auto-renamed to stripped filename on first upload |
| `status` | `"active"` | ✓ | Only active today; reserved for future soft-delete |
| `created_at` | ISO datetime | ✓ | |
| `updated_at` | ISO datetime | ✓ | |
| `last_error` | string \| null | — | Last pipeline or query error for this session |
| `document_count` | int | ✓ | All documents, any status |
| `ready_document_count` | int | ✓ | `status == "embedded"` — queryable |
| `failed_document_count` | int | ✓ | |
| `documents` | `Document[]` | ✓ (may be empty) | Eagerly loaded — no extra round-trip needed |

Example:

```json
{
  "session_id": "f19adb4a-9505-45da-9446-351f3319dbbf",
  "display_name": "quick-start-guide",
  "status": "active",
  "created_at": "2026-04-17T15:01:24.309853Z",
  "updated_at": "2026-04-17T15:01:29.909586Z",
  "last_error": null,
  "document_count": 1,
  "ready_document_count": 1,
  "failed_document_count": 0,
  "documents": [ /* Document[] — see §6.2 */ ]
}
```

### 6.2 `Document`

*Source: `app/schemas/document.py::DocumentResponse`.*

| Field | Type | Required | Notes |
|---|---|---|---|
| `document_id` | string (UUID) | ✓ | |
| `session_id` | string \| null | — | Attached session (null if orphaned) |
| `original_filename` | string | ✓ | As uploaded |
| `mime_type` | string | ✓ | `application/pdf`, `text/plain`, `text/markdown` |
| `status` | enum (see below) | ✓ | |
| `latest_version_id` | string \| null | — | Versioning hook (unused today) |
| `created_at` / `updated_at` | ISO datetime | ✓ | |
| `last_error` | string \| null | — | Failure message from last phase |

**`Document.status` enum (11 values):**

```
uploaded  →  parsing  →  ready        →  structuring  →  structured
                                                            │
                                                            ▼
embedded  ←  embedding  ←  chunked  ←  chunking  ←  reconstructed  ←  reconstructing
                                                            ▲
                                                            │
                                                        failed  (terminal)
```

See §10 for the full state machine.

### 6.3 `Job`

Async job tracking for each pipeline phase. Exposed by `GET /api/jobs/:id` and streamed by `GET /api/jobs/:id/stream`.

| Field | Type | Notes |
|---|---|---|
| `id` | string (UUID) | |
| `document_id` | string (UUID) | |
| `job_type` | `"ingestion" \| "structuring" \| "reconstruction" \| "chunking" \| "embedding"` | One per phase |
| `status` | `"queued" \| "running" \| "completed" \| "failed"` | |
| `progress` | int 0–100 | |
| `message` | string \| null | Freeform status text |
| `error` | string \| null | Populated on `status="failed"` |
| `created_at` / `updated_at` | ISO datetime | |

### 6.4 `SessionQueryRequest`

Request body for `POST /api/sessions/:id/query_stream`.

| Field | Type | Required | Notes |
|---|---|---|---|
| `question` | string | ✓ | Trimmed; must be non-empty |
| `document_ids` | string[] | ✓ | At least one id. Only `ready_document_count > 0` documents produce answers. |
| `limit` | int | — | Default 5; top-k passed to retrieval |

### 6.5 `SessionQueryHistoryItem`

*Source: `app/schemas/query.py::SessionQueryHistoryItem`.* A persisted query row, returned by `GET /api/sessions/:id/queries`.

| Field | Type | Notes |
|---|---|---|
| `query_id` | string (UUID) | |
| `session_id` | string | |
| `document_id` | string \| null | Primary document for the turn |
| `question` | string | |
| `answer` | string | Final answer text with inline `[N]` markers |
| `status` | `"answered"` | (Reserved for future states) |
| `created_at` | ISO datetime string | |
| `confidence` | `"high" \| "medium" \| "low"` | From the responder |
| `pages_cited` | `int[]` | Unique page numbers |
| `sections_cited` | `string[]` | Unique section headings |
| `has_diagrams` | bool | Legacy — always false on current rows |
| `image_paths` | `string[]` | `/assets/...` paths (resolve via §6.10) |
| `context_truncated` | bool | True when retrieval had to drop chunks to fit the budget |
| `artifact` | `Artifact` \| null | Typed artifact; see §6.6 |
| `matches` | `QueryMatch[]` | Always empty on current rows — retained for legacy compat |
| `skill_used` | string \| null | Skill filename the responder rendered (e.g. `default.md`). |
| `event_log` | `AgentEvent[]` \| null | Verbatim live-stream event sequence. Present when `PROX_PERSIST_EVENT_LOG=1` at write time; used by the frontend hydrator for reload parity. |
| `plan`, `verdict`, `tool_calls`, `evidence` | object \| null | Legacy columns retained for reload-parity with older persisted turns. Null on rows written by the current responder. |

### 6.6 `Artifact` (tagged union)

*Source: `app/schemas/query.py::Artifact` + `web/lib/events.ts::AgentArtifactSchema` (Zod discriminated union).*

Canonical wire shape — **every writer is responsible for emitting exactly
this shape**; see §6.6.1 for the normalisation contract.

| Variant (`artifact_type`) | `content` type | `content` example |
|---|---|---|
| `diagram_structural` | `string` (Mermaid `graph` / `classDiagram` / `erDiagram` source) | `"graph LR; Feeder[Wire Feeder] -->|feeds| Torch[Gun]"` |
| `diagram_spatial` | `string` (inline SVG with `viewBox`, primitives, `<text>` labels; no `<script>` / external `href`) | `"<svg viewBox='0 0 400 300' xmlns='http://www.w3.org/2000/svg'><line x1='50' y1='250' x2='350' y2='250' stroke='black'/><text x='200' y='280'>Workpiece</text></svg>"` |
| `flowchart` | `string` (Mermaid source) | `"flowchart TD; A[Unbox]-->B[Power]"` |
| `calculator` | `object` (`CalculatorArtifactPayload`) | `{"current_amps": 200, "duty_cycle_percent": 25}` |
| `configurator` | `object` (`ConfiguratorArtifactPayload`) | `{"process": "MIG", "welding_current_amps": [120, 200]}` |
| `card` | `object` (`CardArtifactPayload`) | `{"title": "Specs", "rows": [{"label": "Max", "value": "200", "unit": "A"}]}` |
| `table` | `object` (`TableArtifactPayload`) — `{title?: string, columns: string[], rows: string[][]}` | `{"title": "MIG vs TIG vs Stick", "columns": ["Process", "Max A"], "rows": [["MIG", "220"], ["TIG", "175"], ["Stick", "175"]]}` |
| `text` | `string` (markdown) | `"## Setup steps\n..."` |

**Diagram-subtype contract:**

- `diagram_structural` carries **topology only** — components + labeled relationships, expressed as Mermaid `graph LR|TD`, `classDiagram`, or `erDiagram`. No geometric coordinates. Every component label must appear in retrieval evidence.
- `diagram_spatial` carries **geometry** — component positions, angles, distances, expressed as inline SVG. Must include an explicit `viewBox`, ≥ 1 `<text>` label, and ≥ 2 primitives (`<line>`, `<rect>`, `<circle>`, `<path>`). The frontend sanitizer rejects `<script>`, `<foreignObject>`, external `href`, and any `on*` attribute. Labels must be grounded in evidence; numeric values verbatim when evidence provides them.

**Table invariants:**

- Every `rows[i]` has exactly `len(columns)` cells. Misaligned rows
  are dropped by the normaliser (logged as
  `[prox:error] code=artifact_shape_mismatch reason=table_row_width`).
- Cells are plain strings. Numbers / None are coerced by the
  normaliser (`None → ""`, `n → str(n)`). No markdown, no links.
- Recommended 2–6 columns and 2–8 rows for readability.

Full field-level rendering guide lives in §9.

### 6.6.1 Normalisation

The responder's tool-use contract says `artifact_payload` is an `object`
(or `null`), so Claude emits dict-shaped payloads for every artifact
variant — including the string-shape ones (`flowchart`, `diagram_*`,
`text`). For those variants Claude may return `{"content": "<source>"}`,
`{"mermaid": "<source>"}`, or `{"source": "<source>"}`.

The **responder normalises to the canonical shape above before**:

1. emitting `EventType.ARTIFACT` on the SSE stream, and
2. persisting the row into `session_queries.artifact`.

Consumers (frontend renderers, history hydrator, Pydantic `Artifact`
response schema) therefore only ever see the canonical shape. The
normaliser accepts the fallback wrapping keys as a safety net but emits
a `[prox:error] code=artifact_shape_mismatch` line when it has to
unwrap — dashboards count those to catch prompt drift early.

When a writer receives something it can't unwrap (e.g. `content = 42`
on a `flowchart` turn), the normaliser returns the empty canonical
value (`""` for string variants, `{}` for dict variants) and logs the
mismatch. The turn still delivers; it just renders as empty.

### 6.7 `Citation`

| Field | Type | Notes |
|---|---|---|
| `marker` | int | The `N` in inline `[N]` markers |
| `page` | int | Page number in the original PDF |
| `section` | string \| null | Heading under which the chunk lived |
| `snippet` | string | Short text preview |
| `document_id` | string | |

### 6.8 `AgentEvent` (discriminated union over SSE)

*Source: `web/lib/events.ts::AgentEventTypeSchema`.* Six types — full payloads and state transitions in §8.

```
plan | evidence | token | artifact | done | error
```

The frontend reducer may still encounter other event names from older
persisted rows (`tool_start`, `tool_end`, `verdict`, `redo`, `block`,
`clarification`, `downgrade`); they are ignored.

### 6.9 `FailureReport`

*Source: `app/schemas/failure_report.py`.*

Input (`FailureReportCreate`):

| Field | Type | Required | Notes |
|---|---|---|---|
| `session_id` | string (UUID) | ✓ | |
| `query_id` | string (UUID) \| null | — | `session_queries.id` if known |
| `question` | string | ✓ | |
| `answer` | string | ✓ | The flagged answer |
| `user_comment` | string \| null | — | Freeform |
| `suggested_page` | int \| null | — | User's guess at the right page |
| `reason_code` | enum \| null | — | `wrong_value \| missing_citation \| paraphrased_safety \| wrong_intent \| other` |

Response adds: `id`, `status` (`open \| triaged \| fixed`), `created_at`.

### 6.10 `Error`

```json
{ "error": { "code": "<string>", "message": "<string>" } }
```

Full code registry in §13.

---

## 7. Endpoints

Grouped into the same 7 folders as `docs/postman/industra-ai.postman_collection.json`. Every entry carries: path → description → params → response → errors → curl → frontend caller.

### 7.1 Health

#### `GET /api/health`

App health check. Exempt from the `X-API-Key` header.

**Response 200:**

```json
{
  "status": "ok",
  "postgres_connected": true,
  "postgres_message": "Connected",
  "redis_connected": true,
  "redis_message": "Connected",
  "weaviate_connected": true,
  "weaviate_message": "Connected",
  "search_backend": "weaviate",
  "collection_name": "Chunks"
}
```

**Errors:** 503 `backend_unavailable` (app down), 504 `backend_timeout`.

**Curl:**

```bash
curl -s http://localhost:8000/api/health | jq .
```

**Called by:** `web/hooks/use-health.ts`.

---

### 7.2 Sessions (9 endpoints)

#### `GET /api/sessions?limit=N`

List sessions, newest first.

- **Query params:** `limit` (int, default 20, max 100).
- **Response 200:** `Session[]`.
- **Curl:** `curl -s 'http://localhost:8000/api/sessions?limit=5' | jq`
- **Called by:** `web/hooks/use-sessions.ts` → `SessionSidebar`, `HistoryView`.

#### `POST /api/sessions`

Create a session.

- **Body (all optional):** `{ "display_name": "..." }`. If absent, defaults to `"Session · <date>"`.
- **Response 201:** `Session` (with `documents: []`).
- **Errors:** 400 on malformed body.
- **Curl:** `curl -s -X POST http://localhost:8000/api/sessions -H 'Content-Type: application/json' -d '{}'`
- **Called by:** `lib/api/sessions.ts::createSession` → `use-ensure-session.ts` → `InputBar` (on first upload/query).

#### `GET /api/sessions/latest`

Most recently created session, or `null` if none exist.

- **Response 200:** `Session | null`.
- **Curl:** `curl -s http://localhost:8000/api/sessions/latest | jq`
- **Called by:** Legacy id-recovery path; not actively used in the current UI.

#### `GET /api/sessions/:id`

Session detail. Returns the eagerly-joined `documents[]` — no extra round-trip needed.

- **Response 200:** `Session` with populated `documents`.
- **Errors:** 404 `not_found`. **Invalid UUID returns 500** (known quirk).
- **Curl:** `curl -s http://localhost:8000/api/sessions/$SID | jq`
- **Called by:** `lib/api/sessions.ts::loadSessionFromStorage`, `hooks/use-session.ts`.

#### `DELETE /api/sessions/:id`

Permanently delete the session and cascade to its documents.

- **Response 204:** empty.
- **Errors:** 404, 500 on invalid UUID.
- **Curl:** `curl -s -X DELETE http://localhost:8000/api/sessions/$SID`
- **Called by:** `lib/api/sessions.ts::deleteSession` → `SessionSidebar` delete button.

#### `GET /api/sessions/:id/documents`

Documents attached to this session. Same shape as `Session.documents` — kept for legacy callers.

- **Response 200:** `{ "session_id": "...", "documents": [ Document, ... ] }`.
- **Curl:** `curl -s http://localhost:8000/api/sessions/$SID/documents | jq`

#### `POST /api/sessions/:id/documents` (multipart)

Upload a document. The route validates size + MIME before persisting.

- **Body:** multipart `file=@<path>`.
- **Response 201 / 202:** `Document` (initial `status: "uploaded"`).
- **Errors:** 400 `empty_file`, 415 `unsupported_media_type`, 413 (file too large — enforced client-side too).
- **Validation:** ≤50 MB, MIME in `{application/pdf, text/plain, text/markdown, text/x-markdown}`.
- **Curl:** `curl -s -X POST http://localhost:8000/api/sessions/$SID/documents -F "file=@files/quick-start-guide.pdf" | jq`
- **Called by:** `lib/api/sessions.ts::uploadDocument` → `InputBar.handleUpload`.

#### `GET /api/sessions/:id/queries`

Full conversation history for a session, oldest → newest.

- **Response 200:** `{ "session_id": "...", "queries": [ SessionQueryHistoryItem, ... ] }`.
- **Curl:** `curl -s http://localhost:8000/api/sessions/$SID/queries | jq '.queries | length'`
- **Called by:** `hooks/use-session-queries.ts` → `useConversationStore.hydrateFromHistory` → `ConversationThread` replay.

#### `POST /api/sessions/:id/query_stream` **(SSE)**

The responder streaming endpoint. See §8 for full event catalogue.

- **Body:** `SessionQueryRequest` — `{ question, document_ids, limit? }`.
- **Headers:** `Accept: text/event-stream`, `Content-Type: application/json`.
- **Response 200 (SSE):** sequence of `data: {"type":"...","payload":{...}}\n\n` frames.
- **Errors (as JSON, pre-stream):**
  - 400 `"At least one document_id is required."`
  - 400 `"Question must not be empty."`
  - 404 Session not found
- **Curl:**

  ```bash
  curl -N -X POST "http://localhost:8000/api/sessions/$SID/query_stream" \
       -H 'Content-Type: application/json' \
       -d "{\"question\":\"What is the duty cycle at 200A?\",\"document_ids\":[\"$DID\"],\"limit\":5}"
  ```

- **Called by:** `hooks/use-agent-stream.ts`.

---

### 7.3 Documents (8 endpoints)

All `/documents/:id/*` are served by the app.

The five phase triggers (`process`, `structure`, `reconstruct`, `chunk`, `embed`) are driven by the pipeline router's async dispatcher inside the app — not directly by the frontend. They remain part of the public contract but are usually invoked indirectly through `process-stream`.

#### `GET /api/documents/:id`

Single document metadata.

- **Response 200:** `Document`.
- **Errors:** 404, 500 on invalid UUID.
- **Curl:** `curl -s http://localhost:8000/api/documents/$DID | jq`

#### `POST /api/documents/:id/process`

Phase 1 — extract pages and raw text. Async; returns a job.

- **Response 202:** `ProcessResponse` (`{document_id, job_id, status:"queued", queue:"ingestion"}`).
- **State:** `uploaded → parsing → ready`, or `→ failed`.
- **Curl:** `curl -s -X POST http://localhost:8000/api/documents/$DID/process | jq`

#### `POST /api/documents/:id/structure`

Phase 2 — identify headings / sections / tables with Claude.

- **Response 202:** `ProcessResponse` (queue `structuring`).
- **State:** `ready → structuring → structured`.
- **Precondition:** `status == "ready"`.
- **Curl:** `curl -s -X POST http://localhost:8000/api/documents/$DID/structure | jq`

#### `POST /api/documents/:id/reconstruct`

Phase 3 — rebuild reading order across columns/pages.

- **Response 202:** `ProcessResponse` (queue `reconstruction`).
- **State:** `structured → reconstructing → reconstructed`.

#### `POST /api/documents/:id/chunk`

Phase 4 — split into retrieval chunks with page/section provenance.

- **Response 202:** `ProcessResponse` (queue `chunking`).
- **State:** `reconstructed → chunking → chunked`.

#### `POST /api/documents/:id/embed`

Phase 5 — embed chunks into the Weaviate `Chunks` collection.

- **Response 202:** `ProcessResponse` (queue `embedding`).
- **State:** `chunked → embedding → embedded`.
- **Errors:** 409 `"Phase 4 (chunking) must be complete before embedding."`

#### `GET /api/documents/:id/pages`

Per-page metadata + extracted image asset paths.

- **Response 200:** a **list** (not an object) where each entry has: `page_number`, `raw_text`, `text_extraction_failed`, `char_count`, `image_paths[]` (list of `/assets/...` paths), `screenshot_path` (`/assets/...` path), `structured` (nested object with `section_title`, `steps[]`, etc.).
- **Example entry:**
  ```json
  {
    "page_number": 1,
    "image_paths": ["/assets/documents/<id>/images/page_001_img_001.png"],
    "screenshot_path": "/assets/documents/<id>/images/page_001_screenshot.png",
    "char_count": 499,
    "structured": { "section_title": "QUICK START GUIDE", "steps": [ ... ] }
  }
  ```
- **Curl:** `curl -s http://localhost:8000/api/documents/$DID/pages | jq 'length'`
- **Called by:** `lib/page-images.ts` → `PageViewer.tsx`, `SourceCard.tsx`.

#### `POST /api/documents/:id/reset`

Reset a document back to `ready` so the pipeline can re-run from Phase 2.

- **Response 200:** `Document` (status flipped to `ready`).
- **Errors:** 409 — with explicit message listing BLOCKED statuses (`parsing`, `structuring`, `reconstructing`, `chunking`, `embedding`) and allowed source statuses (`embedded`, `failed`, `structured`, `reconstructed`, `chunked`).
- **Curl:** `curl -s -X POST http://localhost:8000/api/documents/$DID/reset | jq .status`
- **Called by:** `DocumentChips.tsx` retry button.

---

### 7.4 Jobs (2 endpoints)

#### `GET /api/jobs/:id`

Snapshot of a job.

- **Response 200:** `Job`.
- **Errors:** 404, 500 on invalid UUID.
- **Curl:** `curl -s http://localhost:8000/api/jobs/$JID | jq`

#### `GET /api/jobs/:id/stream` **(SSE)**

Live progress for a single job.

- **Headers:** `Accept: text/event-stream`.
- **Events (wire format: `data: {"event":"...","..."}\n\n`):**
  - `{"event":"update","status":"...","progress":N,...}` — on status/progress change
  - `{"event":"done","status":"completed"}` — terminal
  - `{"event":"error","message":"..."}` — terminal on failure
  - `: heartbeat\n\n` — every few seconds to keep the connection alive
- **Curl:** `curl -N http://localhost:8000/api/jobs/$JID/stream`
- **Called by:** (no live UI caller — used indirectly by `process-stream` via the pipeline dispatcher's job polling).

---

### 7.5 Pipeline (1 endpoint)

#### `GET /api/sessions/:id/documents/:d/process-stream` **(SSE)**

Runs all 5 phases end-to-end, streaming progress. Resumes from the document's current phase.

- **Headers:** `Accept: text/event-stream`.
- **Events (wire format: `event: <type>\ndata: <json>\n\n`):**

  ```
  event: phase_start
  data: {"phase":"process","phase_index":0,"total_phases":5}

  event: phase_progress
  data: {"phase":"process","status":"running","progress":40}

  event: phase_done
  data: {"phase":"process","document_id":"...","status":"ready"}

  event: pipeline_done
  data: {"document_id":"...","final_status":"embedded"}
  ```

  On failure:

  ```
  event: pipeline_error
  data: {"phase":"structure","error":"..."}
  ```

- **Curl:** `curl -N http://localhost:8000/api/sessions/$SID/documents/$DID/process-stream`
- **Called by:** `hooks/use-pipeline-stream.ts` → `DocumentChips.tsx` progress indicator.

---

### 7.6 Failure Reports (3 endpoints)

#### `GET /api/failure-reports`

Open reports, newest first.

- **Response 200:** `FailureReport[]`.
- **Curl:** `curl -s http://localhost:8000/api/failure-reports | jq`

#### `POST /api/failure-reports`

Submit a 👎 report.

- **Body:** `FailureReportCreate`.
- **Response 201:** `FailureReport` (status `"open"`).
- **Errors:** 400 on validation failure.
- **Curl:**

  ```bash
  curl -s -X POST http://localhost:8000/api/failure-reports \
       -H 'Content-Type: application/json' \
       -d "{\"session_id\":\"$SID\",\"question\":\"...\",\"answer\":\"...\",\"reason_code\":\"wrong_value\"}" \
     | jq
  ```

- **Called by:** `FeedbackButtons.tsx::postFailureReport`.

#### `PATCH /api/failure-reports/:id`

Update a report's status / triage notes.

- **Body:** `{ status: "open" | "triaged" | "fixed", triage_note?: string }`.
- **Response 200:** updated `FailureReport`.
- **Errors:** 400 validation, 404 not found.

---

### 7.7 Assets (1 endpoint family)

#### `GET /api/assets/**`

Extracted document page images + other static assets. Served by the app's `StaticFiles` mount at `/api/assets`.

- **Response 200:** binary PNG (`Content-Type: image/png`).
- **Errors:** 404 when the path doesn't exist.
- **Real path patterns** (verified by end-to-end test):
  - Embedded figure: `/api/assets/documents/<document_id>/images/page_<NNN>_img_<NNN>.png`
  - Full-page screenshot: `/api/assets/documents/<document_id>/images/page_<NNN>_screenshot.png`
  - Paths come verbatim from `GET /documents/:id/pages` — don't invent them.
- **Curl:** `curl -s -o page.png http://localhost:8000/api/assets/documents/$DID/images/page_001_img_001.png`
- **Called by:** `lib/api/assets.ts::apiAssetUrl` → `PageViewer.tsx`, `MarkdownContent.tsx`, `ImageArtifact.tsx`, `SourceCard.tsx`. Also whitelisted in `web/next.config.ts::images.remotePatterns` so Next `<Image>` works.

---

## 8. SSE guide

Three endpoints stream. Getting them right is the job.

### 8.1 The three streams at a glance

| Endpoint | Method | Framing | Events | Terminates on |
|---|---|---|---|---|
| `POST /api/sessions/:id/query_stream` | POST | `data: {"type":"...","payload":{...}}\n\n` | 12 `AgentEvent` types (see §8.2) | `type: done` or `type: error` |
| `GET /api/jobs/:id/stream` | GET | `data: {"event":"...","..."}\n\n` | `update`, `done`, `error` | `event: done` / `error` / job status `completed` or `failed` |
| `GET /api/sessions/:id/documents/:d/process-stream` | GET | `event: <type>\ndata: <json>\n\n` | `phase_start`, `phase_progress`, `phase_done`, `pipeline_done`, `pipeline_error` | `pipeline_done` / `pipeline_error` |

Note the framing difference — `query_stream` uses the discriminator *inside* `data` (`type`); the other two use the SSE `event:` field. Both are valid SSE; your parser needs to handle each.

### 8.2 Agent event catalogue (`query_stream`)

All events are `{"type": "<one of the 6>", "payload": {...}}`.

| `type` | Payload (key fields) | What it means |
|---|---|---|
| `plan` | `intent`, `output_type`, `skill`, `confidence`, `source`, `tool_calls` (always `[]`), `query_expansions` (always `[]`), `needs_clarification` (always `false`), `cautious_mode` (always `false`) | Minimal metadata for the turn. Carried for frontend reducer back-compat; values are placeholders since planning is inline in the responder. |
| `evidence` | `chunks` (int), `pages` (int[]), `was_truncated` (bool) | Retrieval finished. |
| `token` | `answer_text`, `confidence_band`, `pages_cited`, `citations`, `unresolved`, `has_artifact` (`false`), `skill_used` | Terminal event on text turns. `answer_text` is the complete body. |
| `artifact` | `answer_text`, `confidence_band`, `pages_cited`, `citations`, `unresolved`, `has_artifact` (`true`), `skill_used`, `artifact` (see §9) | Terminal event on artifact turns. |
| `done` | `budget` (optional) | Normal termination. |
| `error` | `message` (string), `code` (optional), `reason` (optional), `retryable` (optional) | Pre-stream or inline error. `code="llm_unavailable"` + `reason="responder_unavailable"` when the Claude call failed. Frontend renders `ErrorBlock` + Retry. |

**Terminal rule:** the stream is done after `done` or `error`.

**Skill** (`plan.skill`): `default.md` | `safety.md` | `diagram.md`.

**Artifact types** (`artifact.artifact_type` — driven by Claude's
tool_use choice): `text | flowchart | diagram_structural | diagram_spatial | calculator | configurator | card | table`.

### 8.3 Consuming the stream — `fetch` + `ReadableStream`

The canonical implementation is `web/hooks/use-agent-stream.ts` (~150 lines). Study that instead of copying snippets; this section is a high-level walkthrough, not a drop-in recipe.

The pattern, described:

1. `fetch(url, { method, headers: {Accept: "text/event-stream", "Content-Type": "application/json"}, body, signal })`.
2. Guard: `if (!response.ok || !response.body) throw new Error(...)`.
3. `response.body.getReader()` + `TextDecoder("utf-8")`.
4. Loop: `const { done, value } = await reader.read()`. If `done`, break.
5. Decode with `{stream: true}` and append to a rolling buffer.
6. Split on `\n\n`; keep the last partial frame in the buffer.
7. For each frame, look for lines starting with `data: ` (and `event: ` for the `event:`-framed streams). Parse JSON.
8. **Validate** with the Zod schemas in `web/lib/events.ts` before dispatching. Invalid events go to the thinking trail as parse errors — don't crash the turn.
9. Dispatch to the reducer (`web/store/conversation-reducer.ts::reduceEntry`).
10. Handle `AbortSignal` on user cancel: call `abortController.abort()`; `reader.cancel()` is a fallback.

Common pitfalls:

- **Frames split across reads.** A `\n\n` can land mid-chunk; don't assume one frame per `read()`.
- **`data:` can be empty or a comment** (`: heartbeat`). Skip empty / comment lines.
- **Back-pressure.** The reader throttles naturally; no need for manual throttling.

### 8.4 Consuming with `EventSource`

Works for `GET /api/jobs/:id/stream` and `GET /.../process-stream` (both GET). **Does not work for `query_stream`** (POST).

Advantages over `fetch`: auto-reconnect, built-in `onmessage`/`onerror`. Caveat: no custom headers. If `API_KEY_SECRET` is set in prod, `EventSource` can't send `X-API-Key` — you need `fetch`.

### 8.5 Consuming with `curl -N`

For terminal debugging:

```bash
# Pipeline stream
curl -N -H 'Accept: text/event-stream' \
  "http://localhost:8000/api/sessions/$SID/documents/$DID/process-stream"

# Agent query stream (POST)
curl -N -X POST \
  -H 'Accept: text/event-stream' \
  -H 'Content-Type: application/json' \
  -d "{\"question\":\"...\",\"document_ids\":[\"$DID\"],\"limit\":5}" \
  "http://localhost:8000/api/sessions/$SID/query_stream"
```

`-N` disables curl's output buffering.

### 8.6 Disconnect & retry

- **Server-side:** the pipeline dispatcher checks `request.is_disconnected()` between polls and stops early when the client goes away. The responder completes its current turn regardless (it's synchronous today).
- **Client-side:** `query_stream` turns are **not idempotent** — re-POSTing produces a fresh turn, not a resume. Drop the partial and let the user retry.
- **Heartbeats:** `/api/jobs/:id/stream` emits `: heartbeat\n\n` every few seconds; the other two rely on frequent events.

### 8.7 Proxy pitfalls

SSE is fragile through proxies. What we rely on:

- The app returns `StreamingResponse` on SSE endpoints directly — no extra proxy hop. Responses set `Cache-Control: no-cache` and `X-Accel-Buffering: no`.
- Response headers include `Cache-Control: no-cache` + `X-Accel-Buffering: no`.

If you add another hop (nginx, load balancer), you **must** disable response buffering at that layer. Symptoms of buffering: frames arrive in bursts of seconds, or not at all until the stream ends.

### 8.8 Event-order contract

The frontend reducer (`web/store/conversation-reducer.ts`) and the
`AnswerBlock` status machine depend on event order, not just on per-event
shape. The responder pins the following partial order on every turn;
a refactor that breaks it must update both this section and
`tests/agents/test_event_order_contract.py` (which is the executable
contract).

**Happy path** — grounded answer with an artifact:

```
PLAN → EVIDENCE → ARTIFACT → DONE
```

**Variants:**

| Branch | Sequence |
| --- | --- |
| Plain text answer | `PLAN → EVIDENCE → TOKEN → DONE` |
| Artifact answer   | `PLAN → EVIDENCE → ARTIFACT → DONE` |
| No document       | `PLAN → ERROR → DONE` |
| Retrieval failure | `PLAN → ERROR → DONE` |
| Responder failure | `PLAN → EVIDENCE → ERROR → DONE` |

**Invariants enforced by the test suite:**

1. `PLAN` is always first.
2. `DONE` is always last.
3. A successful turn emits exactly one of `TOKEN` or `ARTIFACT` (never both).
4. `ERROR` is followed immediately by `DONE`.

---

## 9. Artifact rendering guide

`artifact_type` is the discriminator. Never render `artifact.content` as a string when `artifact_type` is `calculator`, `configurator`, or `card` — `content` is a typed dict there.

Canonical implementation: `web/components/artifacts/ArtifactRouter.tsx`.

### 9.1 The dispatch

```
switch (artifact.artifact_type) {
  case "diagram":       render Mermaid
  case "flowchart":     render Mermaid
  case "calculator":    render CalculatorArtifact with content as typed props
  case "configurator":  render ConfiguratorArtifact with content as typed props
  case "card":          render CardArtifact with content as typed props
  case "text":          render MarkdownContent
  default:              log to thinking trail, fall back to text rendering
}
```

### 9.2 Variant — `diagram`

- **`content`**: a string containing Mermaid source (`flowchart TD`, `graph LR`, etc.).
- **Renderer**: `mermaid.render()` — see `components/artifacts/ReactArtifact.tsx` (legacy) or the surviving Mermaid renderer.
- **Example payload:**

  ```json
  {
    "artifact_type": "diagram",
    "title": "Polarity setup — DCEN vs DCEP",
    "content": "flowchart TD\nA[Ground clamp] -->|DCEN| B[Workpiece]\nA -->|DCEP| C[Electrode]"
  }
  ```

### 9.3 Variant — `flowchart`

Identical wire shape to `diagram`; kept separate so renderers can apply branching-specific styling.

### 9.4 Variant — `calculator`

- **`content`**: `CalculatorArtifactPayload` dict. *Source: `web/lib/events.ts::CalculatorArtifactPayloadSchema`.*
- **Typical fields** (per the duty-cycle calculator): `inputs[]` with per-field `{name, label, type, min, max, step, default}`, `output` with `{label, unit}`, `formula` string.
- **Renderer:** `components/artifacts/CalculatorArtifact.tsx` — builds an interactive form, live-computes the output.

### 9.5 Variant — `configurator`

- **`content`**: `ConfiguratorArtifactPayload` dict. *Source: `web/lib/events.ts::ConfiguratorArtifactPayloadSchema`.*
- **Typical fields**: a selector tree (process → material → thickness) mapping to recommended wire-feed / voltage output rows.
- **Renderer:** `components/artifacts/ConfiguratorArtifact.tsx`.

### 9.6 Variant — `card`

- **`content`**: `CardArtifactPayload` dict (labelled fields — e.g., "Duty cycle: 25% @ 200A on 240V").
- **Renderer:** `components/artifacts/CardArtifact.tsx`.

### 9.7 Variant — `text`

- **`content`**: markdown string.
- **Renderer:** `components/markdown-content.tsx` (`MarkdownContent`).

### 9.8 Edge cases

- **`artifact: null`** — no artifact for this turn; render answer only.
- **`content` empty string for Mermaid variants** — treat as no artifact; don't try to render an empty diagram.
- **Unknown `artifact_type`** — log to the thinking trail, fall back to a text rendering of `JSON.stringify(content)`. Don't throw.
- **Legacy string-content for typed variants** — older rows persisted `calculator`/`configurator`/`card` as JSON-stringified strings. `web/store/history-hydrate.ts::parseMaybeJson` parses both shapes; follow its pattern when rehydrating elsewhere.

### 9.9 Interaction with citations

- The answer text carries inline `[N]` markers that resolve to `citations[N-1]`.
- Markers are **independent** of the artifact — the artifact doesn't host citations itself.
- `components/conversation/CitedMarkdown.tsx` is the reference renderer for marker-click → `useUIStore.openPageViewer(citation)`.

---

## 10. State flow diagrams

### 10.1 Session lifecycle

```
   ┌─────────────────────────────────────────────────────────────┐
   │                                                             │
   ▼                                                             │
[created]  ──upload doc──▶  [has_docs]  ──first query──▶  [has_queries]
   │                            │                              │
   │                            │                              │
   │                     DELETE /sessions/:id                  │
   │                            ▼                              │
   └─────────────────────▶  [deleted/404]  ◀─────────────────────┘
```

First-upload side-effect: `display_name` auto-rewrites to the stripped filename (≤60 chars) if the name is still the default `"Session · <date>"`.

### 10.2 Document ingestion pipeline

```
[uploaded]
    │  POST /documents/:id/process            (queued — job_type: ingestion)
    ▼
[parsing] ──fail──▶ [failed]◀─────────────────┐
    │                                          │
    ▼                                          │
[ready]                                        │
    │  POST /documents/:id/structure           │
    ▼                                          │
[structuring] ──fail──▶ [failed]◀──────────────┤
    │                                          │
    ▼                                          │
[structured]                                   │
    │  POST /documents/:id/reconstruct         │
    ▼                                          │
[reconstructing] ──fail──▶ [failed]◀───────────┤
    │                                          │
    ▼                                          │
[reconstructed]                                │
    │  POST /documents/:id/chunk               │
    ▼                                          │
[chunking] ──fail──▶ [failed]◀─────────────────┤
    │                                          │
    ▼                                          │
[chunked]                                      │
    │  POST /documents/:id/embed               │
    ▼                                          │
[embedding] ──fail──▶ [failed]◀────────────────┘
    │
    ▼
[embedded] ◀──── queryable ────▶

RESET  POST /documents/:id/reset
   Allowed from: {embedded, failed, structured, reconstructed, chunked}
   Blocked from: {parsing, structuring, reconstructing, chunking, embedding}
   Target state: [ready]  (then run phases 2–5 again)
```

In practice the five POSTs are driven automatically by `GET /api/sessions/:id/documents/:d/process-stream` — the frontend rarely hits them directly.

### 10.3 Agent query turn (over `query_stream` SSE)

```
[pending]
   │
   │  plan event  (may set needs_clarification=true)
   ▼
[planning]
   │
   │  tool_start / tool_end / evidence
   ▼
[retrieving]  ──(plan.needs_clarification)──▶  [clarification] ──▶ END
   │
   │  first token event
   ▼
[streaming]
   │
   │  artifact event  →  verdict event
   │
   │      ┌──(verdict.action=redo)─── increment retryCount, back to [planning]
   │      │
   │      ├──(verdict.action=block)──▶ [blocked] ──▶ END (answer withheld, confidence=low)
   │      │
   │      ├──(verdict.action=accept)──▶ [done] ──▶ END
   │      │
   │      └──(verdict.action=clarify)──▶ [clarification] ──▶ END
   │
   ▼ (on error event at any time)
[error] ──▶ END
```

Reducer reference: `web/store/conversation-reducer.ts::reduceEntry`. The reducer is pure — replay any event list to the same state.

### 10.4 Failure report lifecycle

```
                     PATCH status=triaged
[open]  ─────────────────────────────────▶  [triaged]
   │                                            │
   │          PATCH status=fixed                │
   └────────────────────────────────────────▶  [fixed]
```

Transitions are unidirectional. (`dismissed` existed in earlier drafts of the schema but the live enum is `open | triaged | fixed`.)

---

## 11. Pagination & filtering

| Endpoint | Supported |
|---|---|
| `GET /sessions?limit=N` | `limit` only; newest-first; no cursor, no offset |
| `GET /sessions/:id/queries` | **None** — returns all rows. Known gap |
| `GET /failure-reports` | **None** — returns all open reports |
| `GET /documents/:id/pages` | **None** — returns all pages |

There are no `page`/`offset` parameters, no `Link` headers, no `meta` envelope. Sessions with hundreds of turns will return a large body; this is accepted for now.

---

## 12. Validation rules

| Field | Rule | Enforced by |
|---|---|---|
| Upload file size | ≤ 50 MB | App `sessions.py::upload_session_document` + frontend `InputBar.MAX_UPLOAD_BYTES` |
| Upload MIME | `application/pdf`, `text/plain`, `text/markdown` | App + frontend `ACCEPTED_MIME_TYPES` |
| `question` (query) | non-empty after `.strip()` | `app/routers/query.py::stream_session_query` |
| `document_ids` (query) | non-empty list | Same |
| `session_id` / `document_id` / `job_id` | UUID v4 string | Postgres (hard — invalid formats leak as 500) |
| `reason_code` (failure report) | one of the 5 enum values or null | `FailureReportCreate` Pydantic model |
| `status` (failure report update) | one of `open \| triaged \| fixed` | `FailureReportUpdate` Pydantic model |
| `display_name` (session) | ≤ 60 chars after trim | Auto-truncated on upload auto-rename |

Pre-validate in the frontend where it's cheap; the backend enforces the same rules on the authoritative boundary.

---

## 13. Error cases

Every 4xx/5xx passes through `app/middleware.py::register_error_handlers` and arrives as `{"error": {"code": "...", "message": "..."}}`.

| `error.code` | HTTP | Trigger |
|---|---|---|
| `bad_request` | 400 | Malformed body / missing required field |
| `empty_file` | 400 | Upload with zero bytes |
| `missing_api_key` | 401 | `X-API-Key` absent when `API_KEY_SECRET` is set |
| `invalid_api_key` | 401 | `X-API-Key` didn't match |
| `missing_internal_token` | 401 | Internal-only; should never reach browser |
| `not_found` | 404 | Unknown session / document / report |
| `conflict` | 409 | `/documents/:id/reset` in BLOCKED state; `/embed` before `chunked` |
| `unsupported_media_type` | 415 | Upload MIME not in allow-list |
| `unprocessable` | 422 | Pydantic validation failure |
| `backend_error` | any ≥500 | Forwarded from app after normalisation |
| `backend_unavailable` | 503 | App unreachable (connection refused) |
| `backend_timeout` | 504 | App took too long to respond |
| `service_unavailable` | 503 | Upstream dependency (Postgres / Weaviate / Redis / Anthropic) down |

### Known gaps (document honestly, fix later)

- **Invalid UUIDs return `500 backend_error`** rather than `404 not_found`. Postgres rejects the UUID parse upstream of the handler. Separate ticket.
- **Pipeline `pipeline_error` events** carry backend exception messages in `error` — OK for dev, but consider sanitising for prod.
- **`GET /jobs/:id` returns `"id": null`** in the response body (other fields populate correctly). Handler field mapping bug; the job does exist. Clients should pass through the id they already have rather than read it from the response.

### 13.1 SSE `error` event codes

The `query_stream` SSE channel can emit an `error` event mid-stream when the responder can't satisfy the turn. The shape is:

```json
{
  "type": "error",
  "payload": {
    "code":      "diagram_generation_failed",
    "reason":    "payload_missing",
    "message":   "Couldn't render the requested artifact. Try rephrasing or retry.",
    "retryable": true,
    "intent":    "diagram",
    "expected_output_type": "diagram_spatial"
  }
}
```

Frontend clients dispatch on `code` to render a toast / inline notice; `reason` is for telemetry only (don't branch UX on it). Every error event is followed by a `done` event, so the stream always terminates cleanly.

| `code` | `reason` values | Trigger | `retryable` |
|---|---|---|---|
| `no_document` | `no_document_id` | Request omitted `document_ids` and the session has no attached document. | `false` |
| `no_document` | `document_not_embedded` | Document exists but ingestion hasn't finished (`status != "embedded"`). | `true` |
| `retrieve_failed` | `retrieve_exception` | Hybrid retrieval raised (Weaviate / Postgres / BGE-M3 blip). | `true` |
| `diagram_generation_failed` | `payload_missing` | Diagram intent but Claude omitted `artifact_payload` entirely (max-tokens truncation — see `generate_diagram.md` skill cap + responder widen-retry). | `true` |
| `diagram_generation_failed` | `artifact_type_text_for_nontext_intent` | Diagram intent but Claude returned `artifact_type: "text"` instead of SVG. | `true` |
| `diagram_generation_failed` | `payload_empty_dict` / `payload_empty_string` | Payload structurally empty. | `true` |
| `diagram_generation_failed` | `normalise_returned_empty` | Normaliser rejected the shape (unrecognised wrapper key, malformed SVG). | `true` |
| `diagram_generation_failed` | `svg_malformed_unrecoverable` | `SVG_NORMALISER_ENABLED` is on: both the initial SVG and the XML-escape-hint retry failed tiered repair (preprocess → strict XML → HTML-lenient fallback). Indicates sustained model drift; tighten the skill prompt if the rate climbs. | `true` |
| `flowchart_generation_failed` | `mermaid_malformed_unrecoverable` | `MERMAID_NORMALISER_ENABLED` is on: both the initial Mermaid and the apostrophe-rewrite-hint retry failed tiered repair (preprocess → header → label sanitise → structural gate). Same drift class as `svg_malformed_unrecoverable` but for the flowchart pipeline. | `true` |
| `flowchart_generation_failed` | `normalise_returned_empty` | Mermaid normaliser rejected the shape (unrecognised declaration, structurally empty body, no edges). | `true` |
| `artifact_empty_after_normalise` | same as above | Non-text, non-diagram intent with an empty artifact after normalisation. Reserved for future non-text intents. | `true` |
| `llm_unavailable` | `responder_unavailable` | Both primary Claude attempts and the no-memory + templated fallbacks returned `None`. Functionally unreachable today; kept as defence-in-depth. | `true` |

**No-hits is NOT an error.** When retrieval returns zero chunks the stream emits a normal `token` event with a templated "couldn't find this in the document" answer and `confidence_band: "low"`. Clients render it as any other answer.

**Startup-time errors** (missing skill files, missing frontmatter) are surfaced by the skill-registry startup check — the FastAPI process refuses to start rather than serve traffic with a silently-degraded pipeline. Ops sees `SkillRegistryError: skill registry check failed — missing or unparseable: [...]` in the app's startup log.

---

## 14. Rate limiting

**None today.** Rate-limiting is an open slot. Frontend should not assume a limit; backend does not advertise one.

---

## 15. Environments

| Env | App | Notes |
|---|---|---|
| Local dev | `http://localhost:8000/api` | `docs/dev-run.md` |
| Staging | — | Not provisioned |
| Production | — | Not provisioned |

There is no hosted deployment today. `docker-compose.yml` runs the infra services (Postgres / Redis / Weaviate) but not `app` — that runs via `uv run uvicorn …` in a separate shell.

---

## 16. Example full flow

End-to-end from zero to a rendered answer. See Quick Start (§2) for the curl transcript; this section describes the **frontend contract** per step.

1. **Create session** — `POST /api/sessions` → `session_id`. Frontend stores it in `useSessionStore`; navigates to `/sessions/<id>`.
2. **Upload PDF** — `POST /api/sessions/:id/documents` (multipart). Frontend adds the doc to `useDocumentStore`; renders a progress chip.
3. **Ingest pipeline** — `GET /api/sessions/:id/documents/:d/process-stream` (SSE). `use-pipeline-stream.ts` consumes `phase_start` / `phase_progress` / `phase_done` ×5 / `pipeline_done`; updates `useDocumentStore.updateDocumentStatus`. On `pipeline_done` the doc is `embedded` and queryable.
4. **Ask a question** — `POST /api/sessions/:id/query_stream` (SSE). `use-agent-stream.ts` consumes the 12-event stream, feeds each event through `conversation-reducer.ts`, which moves the `ConversationEntryV2` through `pending → planning → retrieving → streaming → done`. Answer text renders incrementally via `token` events; artifact materializes on the `artifact` event; confidence badge renders on `verdict`.
5. **Render artifact** — `ArtifactRouter` dispatches on `artifact.artifact_type` (§9). Citations `[N]` in answer text wire to `PageViewer` via `useUIStore.openPageViewer`.
6. **Rehydrate history** — on page reload, `GET /api/sessions/:id/queries` replays past turns. `use-session-queries.ts` calls `hydrateFromHistory`, which synthesises an event sequence per row and feeds it through the same reducer — so replayed turns use identical render code as live ones.

If any step breaks, the frontend's thinking trail surfaces a parse error with the offending event payload — that's your first debugging target.

---

## 17. Frontend file mapping

Reverse index: "which file in `web/` talks to this endpoint?" Update this table in the same commit that adds a new endpoint.

| Endpoint | Wrapper / call site | Hook(s) | Store(s) touched | Component(s) that render |
|---|---|---|---|---|
| `GET /health` | inline `apiClient.get` | `hooks/use-health.ts` | — | (dev only) |
| `GET /sessions` | inline `apiClient.get` | `hooks/use-sessions.ts` | `useSessionStore` via SWR | `SessionSidebar.tsx`, `HistoryView.tsx` |
| `POST /sessions` | `lib/api/sessions.ts::createSession` | `hooks/use-ensure-session.ts` | `useSessionStore`, `useConversationStore.setLoadedSessionId` | `InputBar.tsx` (trigger) |
| `GET /sessions/latest` | `lib/api.ts` (legacy, deletable) | — | `lib/session-name.ts` | (id-recovery only) |
| `GET /sessions/:id` | `lib/api/sessions.ts::loadSessionFromStorage` | `hooks/use-session.ts` | `useSessionStore`, `useDocumentStore` | `app/sessions/[id]/page.tsx` |
| `DELETE /sessions/:id` | `lib/api/sessions.ts::deleteSession` | — | `useSessionStore` | `SessionSidebar.tsx` delete |
| `GET /sessions/:id/documents` | — | joined into `use-session.ts` | `useDocumentStore` | `DocumentChips.tsx` |
| `POST /sessions/:id/documents` | `lib/api/sessions.ts::uploadDocument` | inline in `InputBar` | `useDocumentStore.addDocument` | `InputBar.tsx` paperclip |
| `GET /sessions/:id/queries` | — | `hooks/use-session-queries.ts` | `useConversationStore.hydrateFromHistory` | `ConversationThread.tsx` replay |
| `POST /sessions/:id/query_stream` | — | `hooks/use-agent-stream.ts` | `useConversationStore.applyEventV2` | `AnswerBlock.tsx`, `ThinkingChips.tsx`, `ThinkingTrail.tsx`, `ArtifactRouter.tsx` |
| `GET /sessions/:id/documents/:d/process-stream` | — | `hooks/use-pipeline-stream.ts` | `useDocumentStore.updateDocumentStatus` | `DocumentChips.tsx` progress |
| `POST /documents/:id/process` … `/embed` | — | (pipeline-triggered only) | — | — |
| `GET /documents/:id` | — | inline in pipeline flow | `useDocumentStore` | `DocumentChips.tsx` |
| `GET /documents/:id/pages` | `lib/page-images.ts` | — | — | `PageViewer.tsx`, `SourceCard.tsx` |
| `POST /documents/:id/reset` | inline `fetch` | — | `useDocumentStore` | `DocumentChips.tsx` retry |
| `GET /jobs/:id`, `/jobs/:id/stream` | — | (legacy — no live caller) | — | — |
| `POST /failure-reports` | `apiClient.post` inline | — | — | `FeedbackButtons.tsx` |
| `GET /failure-reports`, `PATCH /:id` | — | (not called by UI today) | — | — |
| `GET /assets/**` | `lib/api/assets.ts::apiAssetUrl` | — | — | `PageViewer.tsx`, `MarkdownContent.tsx`, `ImageArtifact.tsx`, `SourceCard.tsx` |

**Rows with `—`** in "hook" but a populated "wrapper" column are called imperatively from components (not via SWR).

**Pipeline-triggered-only rows** have no frontend caller by design — the frontend hits `process-stream` once, and the pipeline dispatcher inside the app hits the five `/documents/:id/<phase>` endpoints in sequence.

---

## 18. Notes for frontend developers

- **SSE disconnects happen.** `query_stream` turns are not idempotent — drop the partial and let the user retry. `process-stream` is server-driven and resumes from the document's current phase, so a reconnect is safe.
- **Validate before sending.** Upload size (50 MB) and MIME allow-list are cheaper to enforce client-side than to eat a 4xx round-trip.
- **Never trust missing fields.** `Session.documents[]` can be empty. `SessionQueryHistoryItem.artifact` can be null. `Citation.section` can be null.
- **Use typed models.** `web/lib/types.ts` is the frontend's source of truth; it mirrors `app/schemas/*.py`. Don't hand-roll.
- **snake_case on the wire, camelCase internally.** Map at the axios boundary; don't spread raw payloads into the UI state.
- **Validate every SSE event with Zod.** `web/lib/events.ts` has schemas for all 12 agent event types. Invalid events go to the thinking trail as parse errors — don't silently swallow them.
- **Citations are independent of artifacts.** `[N]` markers in answer text resolve to `citations[N-1]`; markers in an artifact's text fields are not automatically wired.
- **Artifact dispatch is mandatory.** See §9. If `artifact_type` is `calculator`/`configurator`/`card`, `content` is a typed dict — render the matching component, don't stringify.

---

## 19. What we include beyond the standard template

Checklist of the extras commonly missed, with pointers to where each lives:

| Item | Where |
|---|---|
| Sample Postman collection | `docs/postman/industra-ai.postman_collection.json` + Quick Start §2 |
| Curl examples | §7 (one per endpoint), §2, §8.5 |
| SSE code patterns | §8 + `web/hooks/use-agent-stream.ts`, `use-pipeline-stream.ts` |
| Artifact rendering patterns | §9 + `web/components/artifacts/ArtifactRouter.tsx` |
| State flow diagrams | §10 (4 diagrams) |
| Frontend file mapping | §17 (reverse index table) |
| Edge cases | §9.8 (artifacts), §13 (errors), §17 (null/empty fields) |
| Time format | §5 — ISO 8601 UTC `Z` |
| Enum registries | §6 (per-model), §8.2 (agent events + intent + output type), §6.9 (failure report) |
| Field naming consistency | §5 — snake_case wire / camelCase internal, mapped at axios boundary |
| Source-of-truth footnotes | Every model and endpoint footnotes its `app/schemas/…` or `web/lib/…` file |

### PR-gate rule

When a PR adds, changes, or removes an endpoint, the author must update **§7** (endpoint block), **§10** (if state machine changes), and **§17** (frontend caller) in the same commit. Add this line to the project PR template.

### Maintenance order of operations

1. Change code.
2. Update `docs/api-contract.md` (endpoint inventory).
3. Update this file in the right sections (listed in the PR-gate rule).
4. Re-run the Postman collection top-to-bottom; if any folder's happy path breaks, the docs and the code are out of sync.
5. Commit.

---

*End of API reference. When this page drifts, the Postman collection is the running proof of the current contract — compare against `docs/postman/industra-ai.postman_collection.json`.*

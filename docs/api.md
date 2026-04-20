# Prox API reference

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

Prox is a multimodal RAG system for the Vulcan OmniPro 220 welder owner's manual. Users upload a PDF, the system runs a 5-phase ingestion pipeline (parse → structure → reconstruct → chunk → embed), and then queries flow through an agent orchestrator that plans, retrieves, drafts, verifies, and streams a citation-grounded answer — optionally with a typed interactive artifact (diagram, calculator, configurator, card).

```
┌────────────┐   :3000              ┌──────────────┐   :8001        ┌──────────────┐
│  Next.js   │ ───────────────────▶ │  Gateway     │ ─────────────▶ │     App      │
│  (browser) │   /api/**            │  (BFF)       │  internal      │   (FastAPI)  │
└────────────┘                      │  :8000       │  token         │              │
                                    └──────────────┘                 └──────┬───────┘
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

**Prereq:** `app` on `:8001`, `gateway` on `:8000`, Postgres / Redis / Weaviate up. See `docs/dev-run.md`.

```bash
# 1. Health (gateway → app round-trip)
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

# 5. Ask a question (SSE — streams plan → evidence → tokens → artifact → verdict → done)
curl -N -X POST "http://localhost:8000/api/sessions/$SID/query_stream" \
     -H 'Content-Type: application/json' \
     -d "{\"question\":\"What is the duty cycle at 200A on 240V?\",\"document_ids\":[\"$DID\"],\"limit\":5}"

# 6. Confirm the turn landed in history
curl -s "http://localhost:8000/api/sessions/$SID/queries" | jq '.queries[-1].question'
```

**Prefer a GUI?** Import `docs/postman/prox.postman_collection.json` + `.postman_environment.json`. The Sessions folder runs top-to-bottom with auto-chained IDs.

**Troubleshooting (read-left-to-right):**

| Symptom | Likely cause | Fix |
|---|---|---|
| `curl: (7) Failed to connect` | Services not up | `docs/dev-run.md` boot order |
| `{"error":{"code":"missing_api_key",…}}` | `API_KEY_SECRET` set on gateway; curl isn't sending `X-API-Key` | Add `-H "X-API-Key: <secret>"` or unset the env var |
| `502 Bad Gateway` on SSE | Gateway couldn't parse backend stream | Check `app` log; usually a crash in the SSE producer |
| `500 Internal Server Error` on a valid-looking UUID | Known quirk: Postgres rejects malformed UUIDs | Use a real UUID (run step 2 first) |
| `/sessions/latest` returns `null` | No sessions exist yet | Create one with step 2 |

---

## 3. Base URL & versioning

| Environment | Base URL | Notes |
|---|---|---|
| Local dev | `http://localhost:8000/api` | Gateway on 8000; app is internal-only on 8001 |
| Staging | — | Not yet provisioned |
| Production | — | Not yet provisioned |

**Versioning: none yet.** The gateway-refactor plan Phase 5 calls for `/api/v1/**`; until then, breaking changes are coordinated via handoff docs. If you see a breaking-change PR, the author must update this file in the same commit (see §19 for the PR-gate rule).

---

## 4. Authentication

Two separate auth boundaries. The browser only ever sees one of them.

| Boundary | Header | Env var | Set by | Checked by |
|---|---|---|---|---|
| Browser → Gateway | `X-API-Key: <secret>` | `NEXT_PUBLIC_API_KEY` (frontend) + `API_KEY_SECRET` (gateway) | Frontend | Gateway `APIKeyMiddleware` |
| Gateway → App | `X-Internal-Token: <secret>` | `INTERNAL_TOKEN` (both) | Gateway (auto-injected) | App `InternalTokenMiddleware` |

**Dev mode (default):** both env vars unset → both middlewares become no-ops, all requests pass. Use this for local curl and Postman.

**Prod mode:** set `API_KEY_SECRET` on the gateway; frontend must send the same value as `X-API-Key`. Set `INTERNAL_TOKEN` on both gateway and app with matching values; the gateway injects the header on every forwarded request.

**Exempt paths:**

- `/api/health` (gateway `APIKeyMiddleware`) — liveness probe must work without the public key
- `/health` (app `InternalTokenMiddleware`) — internal liveness probe

There is **no** user-level login, no JWT, no refresh token. Prox is single-user today.

---

## 5. Common rules

### Headers you send

| Header | When | Value |
|---|---|---|
| `Content-Type: application/json` | Most POST / PATCH | |
| `Content-Type: multipart/form-data` | Only `POST /sessions/:id/documents` | Let your HTTP library set the boundary |
| `X-API-Key: <secret>` | Always, in prod | From `API_KEY_SECRET` |
| `Accept: text/event-stream` | SSE endpoints | Required so the gateway's proxy detects streaming |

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

Guaranteed by `gateway/utils/errors.py::normalize_response_body`. The app internally raises `HTTPException(detail=…)`; the gateway rewraps before it reaches you.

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
| 502 | Bad gateway | Gateway couldn't interpret app response |
| 503 | Backend unavailable | App unreachable |
| 504 | Backend timeout | App took too long |

### Naming + timestamps + IDs

- **Wire format is `snake_case`** (Python convention). The frontend preserves `snake_case` internally — no `camelCase` mapping. See `docs/rfcs/frontend-naming.md` for the trade-off and the Phase F RFC that ratified it.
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
| `confidence` | `"high" \| "medium" \| "low"` | From verifier |
| `pages_cited` | `int[]` | Unique page numbers |
| `sections_cited` | `string[]` | Unique section headings |
| `has_diagrams` | bool | True when evidence included extracted diagrams |
| `image_paths` | `string[]` | `/assets/...` paths (resolve via §6.10) |
| `context_truncated` | bool | True when retrieval had to drop chunks to fit the budget |
| `artifact` | `Artifact` \| null | Typed artifact; see §6.6 |
| `matches` | `QueryMatch[]` | Top-N retrieved chunks with provenance |
| `plan` | `PlanEventPayload` \| null | The persisted planner output — intent, output_type, skill, tool_calls plan, confidence. `null` for pre-Phase-Q rows. |
| `verdict` | `VerdictEventPayload` \| null | The persisted verifier verdict — action, grounded, safety_ok, reason, source. `null` for pre-Phase-Q rows. |
| `tool_calls` | `ToolInvocation[]` \| null | Tools that actually fired on the turn, in dispatch order, with the `ok` flag from the matching `tool_end`. `null` for pre-Phase-Q rows. |
| `evidence` | `EvidenceEventPayload` \| null | Retrieval summary — chunks, data_hits, was_truncated, pages, data_pages, tool_errors. `null` for pre-Phase-Q rows. |
| `skill_used` | string \| null | Skill filename the responder rendered (e.g. `duty_cycle.md`). |
| `event_log` | `AgentEvent[]` \| null | Verbatim live-stream event sequence. Optional — present when `PROX_PERSIST_EVENT_LOG=1` at write time; used by the frontend hydrator for byte-identical reload parity. |

### 6.6 `Artifact` (tagged union)

*Source: `app/schemas/query.py::Artifact` + `web/lib/events.ts::AgentArtifactSchema` (Zod discriminated union).*

Canonical wire shape — **every writer is responsible for emitting exactly
this shape**; see §6.6.1 for the normalisation contract.

| Variant (`artifact_type`) | `content` type | `content` example |
|---|---|---|
| `diagram` *(deprecated — W-7)* | `string` (Mermaid source) | `"graph LR; A-->B"` |
| `diagram_structural` *(W-7)* | `string` (Mermaid `graph` / `classDiagram` / `erDiagram` source) | `"graph LR; Feeder[Wire Feeder] -->|feeds| Torch[Gun]"` |
| `diagram_spatial` *(W-7)* | `string` (inline SVG with `viewBox`, primitives, `<text>` labels; no `<script>` / external `href`) | `"<svg viewBox='0 0 400 300' xmlns='http://www.w3.org/2000/svg'><line x1='50' y1='250' x2='350' y2='250' stroke='black'/><text x='200' y='280'>Workpiece</text></svg>"` |
| `flowchart` | `string` (Mermaid source) | `"flowchart TD; A[Unbox]-->B[Power]"` |
| `calculator` | `object` (`CalculatorArtifactPayload`) | `{"current_amps": 200, "duty_cycle_percent": 25}` |
| `configurator` | `object` (`ConfiguratorArtifactPayload`) | `{"process": "MIG", "welding_current_amps": [120, 200]}` |
| `card` | `object` (`CardArtifactPayload`) | `{"title": "Specs", "rows": [{"label": "Max", "value": "200", "unit": "A"}]}` |
| `table` | `object` (`TableArtifactPayload`) — `{title?: string, columns: string[], rows: string[][]}` | `{"title": "MIG vs TIG vs Stick", "columns": ["Process", "Max A"], "rows": [["MIG", "220"], ["TIG", "175"], ["Stick", "175"]]}` |
| `text` | `string` (markdown) | `"## Setup steps\n..."` |

**Diagram-subtype contract (Phase W-7):**

- `diagram_structural` carries **topology only** — components + labeled relationships, expressed as Mermaid `graph LR|TD`, `classDiagram`, or `erDiagram`. No geometric coordinates. Grounded at "hard" tier (v3 Phase 4): every component label must appear in retrieval evidence.
- `diagram_spatial` carries **geometry** — component positions, angles, distances, expressed as inline SVG. Must include an explicit `viewBox`, ≥ 1 `<text>` label, and ≥ 2 primitives (`<line>`, `<rect>`, `<circle>`, `<path>`). Sanitizer rejects `<script>`, `<foreignObject>`, external `href`, and any `on*` attribute. Grounded at "soft-with-constraints" tier: labels grounded, numeric values verbatim when evidence provides them.
- `diagram` (legacy) is retained for one deprecation phase so older persisted rows rehydrate cleanly; the planner stops emitting it in W-8. New turns emit `diagram_structural` or `diagram_spatial`. Frontend router treats `diagram` as a synonym for `diagram_structural`.

**Table invariants (Phase U):**

- Every `rows[i]` has exactly `len(columns)` cells.  Misaligned rows
  are dropped by the normaliser (logged as
  `[prox:error] code=artifact_shape_mismatch reason=table_row_width`).
- Cells are plain strings.  Numbers / None are coerced by the
  normaliser (`None → ""`, `n → str(n)`).  No markdown, no links in
  v1.
- Directive recommends 2–6 columns and 2–8 rows for readability.

Full field-level rendering guide lives in §9.

### 6.6.1 Normalisation (Phase T)

The responder's tool-use contract says `artifact_payload` is an `object`
(or `null`), so Claude emits dict-shaped payloads for every artifact
variant — including the string-shape ones (`flowchart`, `diagram`,
`text`).  For those three variants Claude may return `{"content":
"<source>"}`, `{"mermaid": "<source>"}`, or `{"source": "<source>"}`.

The **orchestrator normalises to the canonical shape above before**:

1. emitting `EventType.ARTIFACT` on the SSE stream, and
2. persisting the row into `session_queries.artifact`.

Consumers (frontend `MermaidArtifact`, history hydrator, pydantic
`Artifact` response schema) therefore only ever see the canonical
shape.  The normaliser accepts the fallback wrapping keys as a safety
net but emits a `[prox:error] code=artifact_shape_mismatch` line when
it has to unwrap — dashboards count those to catch prompt drift early.

When a writer receives something it can't unwrap (e.g. `content = 42`
on a `flowchart` turn), the normaliser returns the empty canonical
value (`""` for string variants, `{}` for dict variants) and logs the
mismatch.  The turn still delivers; it just renders as empty.

### 6.7 `Citation`

| Field | Type | Notes |
|---|---|---|
| `marker` | int | The `N` in inline `[N]` markers |
| `page` | int | Page number in the original PDF |
| `section` | string \| null | Heading under which the chunk lived |
| `snippet` | string | Short text preview |
| `document_id` | string | |

### 6.8 `AgentEvent` (discriminated union over SSE)

*Source: `web/lib/events.ts::AgentEventTypeSchema`.* Twelve types — full payloads and state transitions in §8.

```
plan | tool_start | tool_end | evidence | token |
artifact | clarification | verdict | redo | block | done | error
```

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

Grouped into the same 7 folders as `docs/postman/prox.postman_collection.json`. Every entry carries: path → description → params → response → errors → curl → frontend caller.

### 7.1 Health

#### `GET /api/health`

Gateway → app round-trip. Exempt from both auth headers.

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

### 7.2 Sessions (11 endpoints)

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

Upload a document. This is a **dedicated gateway route** (validates size + MIME + auto-invalidates caches).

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

The agent orchestrator streaming endpoint. See §8 for full event catalogue.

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

#### `GET /api/sessions/:id/memory` (Phase Y)

Returns the current session-memory snapshot. Shape:

```json
{
  "session_id": "...",
  "namespaces": {
    "session_state":    { "content": { ... }, "version": 3, "updated_at": "2026-04-19T..." },
    "document_context": { "content": { ... }, "version": 1, "updated_at": "..." },
    "user_context":     { "content": { ... }, "version": 2, "updated_at": "..." }
  }
}
```

- **Response 200:** Snapshot (empty `namespaces: {}` when nothing is stored — no 404). Does not assert session existence; memory is session-scoped and an empty snapshot is the honest "nothing here" answer.
- **Privacy:** user-visible inspection of what the agent has remembered. Pairs with the DELETE endpoint so users can wipe without dropping the session.

#### `DELETE /api/sessions/:id/memory` (Phase Y)

Wipe every namespace for a session without deleting the session itself. Idempotent.

- **Response 200:** `{ "session_id": "...", "cleared": <int> }`. Calling on an empty session returns `cleared: 0` — no 404.
- **Cascade:** `DELETE /api/sessions/:id` already drops memory rows via the session FK `ON DELETE CASCADE` (plus a defensive explicit `DELETE FROM session_memory`). This endpoint is the targeted wipe.

---

### 7.3 Documents (8 endpoints)

All `/documents/:id/*` are served by the app directly via the gateway catch-all, **except** `/process-stream` which is a dedicated gateway SSE route (see §7.5).

The five phase triggers (`process`, `structure`, `reconstruct`, `chunk`, `embed`) are called **by the gateway's pipeline orchestrator** — not directly by the frontend. They exist as a public contract but are usually driven indirectly through `process-stream`.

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
- **Called by:** (no live UI caller — used indirectly by `process-stream` via the gateway's own job polling).

---

### 7.5 Pipeline (1 endpoint)

#### `GET /api/sessions/:id/documents/:d/process-stream` **(SSE — dedicated gateway route)**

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

Extracted document page images + other static assets. Served by the app's `StaticFiles` mount at `/assets`, forwarded through the gateway catch-all.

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

All events are `{"type": "<one of the 12>", "payload": {...}}`.

| `type` | Payload (key fields) | What it means |
|---|---|---|
| `plan` | `intent`, `output_type`, `skill`, `confidence`, `tool_calls`, `query_expansions`, `needs_clarification`, `clarification_question?`, `cautious_mode` | Planner chose an intent + output type + skill |
| `tool_start` | `tool`, `parallel` | A retrieval / data tool is about to run |
| `tool_end` | `tool`, `ok`, `error?` | Tool returned (ok) or failed (with error) |
| `evidence` | `chunks`, `pages`, `data_hits`, `data_pages`, `tool_errors`, `was_truncated` | Retrieval results consolidated |
| `token` | `chunk` (string, optional); `answer_text` (string, optional, summary variant); `confidence_band`, `pages_cited`, `citations`, `unresolved`, `has_artifact`, `skill_used` (all optional, summary variant) | Two variants. **Streaming variant**: `chunk` carries one delta to concatenate. **Summary variant**: the single end-of-turn emission for no-artifact responses — `answer_text` is the finalised body, `chunk` is absent. Clients must accept both. |
| `artifact` | `answer_text` (string), `confidence_band`, `pages_cited`, `citations`, `unresolved`, `has_artifact`, `skill_used`, `artifact` (see §9) | Typed artifact produced alongside the text. `answer_text` carries the prose body so clients don't need a reload round-trip. |
| `clarification` | `intent`, `reason`, `question` | Planner needs a follow-up; stream ends here |
| `verdict` | `action` (`accept` \| `redo` \| `clarify` \| `block`), `grounded`, `safety_ok`, `reason`, `source`, `latency_ms`, `missing_safety_notes`, `ungrounded_spans` | Verifier's decision after the draft |
| `redo` | `reason` | Verifier rejected the draft; new attempt follows (verdict + tokens re-emitted) |
| `block` | same as `verdict` (action=block) | Terminal block — answer withheld, confidence=low |
| `done` | `{}` | Normal termination |
| `error` | `message` (string), `retryable` (bool, optional), `code` (string, optional), `reason` (string, optional) | Pre-stream/inline error; client should surface & stop. Phase R-3: the orchestrator emits this with `code="llm_unavailable"` + `reason` ∈ {`responder_unavailable`, `responder_max_tokens`, `responder_api_error`, `responder_no_tool_use`} when the responder's LLM call fails twice — replaces the silent canned-paragraph fallback that used to land as a verdict.accept answer. Frontend renders `ErrorBlock` + Retry. |

**Terminal rule:** the stream is done after `done`, `error`, `block`, or `clarification`. The server does not send anything after.

**Intent enum** (`plan.intent`): `troubleshooting | setup | specs | duty_cycle | safety | image_explain | general`.

**OutputType enum** (`plan.output_type`): `text | flowchart | diagram | calculator | configurator | card | clarification`.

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

- **Server-side:** the pipeline orchestrator checks `request.is_disconnected()` between polls and stops early when the client goes away. The agent orchestrator completes its current turn regardless (it's synchronous today).
- **Client-side:** `query_stream` turns are **not idempotent** — re-POSTing produces a fresh turn, not a resume. Drop the partial and let the user retry.
- **Heartbeats:** `/api/jobs/:id/stream` emits `: heartbeat\n\n` every few seconds; the other two rely on frequent events.

### 8.7 Proxy pitfalls

SSE is fragile through proxies. What we rely on:

- Gateway `proxy.py` detects `text/event-stream` in the `Accept` header and switches to `aiter_raw()` streaming instead of buffering.
- Response headers include `Cache-Control: no-cache` + `X-Accel-Buffering: no`.

If you add another hop (nginx, load balancer), you **must** disable response buffering at that layer. Symptoms of buffering: frames arrive in bursts of seconds, or not at all until the stream ends.

### 8.8 Event-order contract (Phase V)

The frontend reducer (`web/store/conversation-reducer.ts`) and the
`AnswerBlock` status machine depend on event order, not just on per-event
shape. The orchestrator pins the following partial order on every turn;
a refactor that breaks it must update both this section and
`tests/agents/test_event_order_contract.py` (which is the executable
contract).

**Happy path** — grounded answer with an artifact:

```
PLAN → TOOL_START* → TOOL_END* → EVIDENCE → [TOKEN(stage=reasoning)?] → VERDICT → ARTIFACT → DONE
```

**Variants:**

| Branch | Sequence (after EVIDENCE) |
| --- | --- |
| Plain text answer | `[TOKEN(stage=reasoning)?] → VERDICT → TOKEN → DONE` |
| Reasoning skipped | identical with the bracketed event omitted (Plan's `requires_reasoning=false`) |
| Verifier REDO     | `… → VERDICT(redo) → REDO → VERDICT → ARTIFACT/TOKEN → DONE` |
| Verifier BLOCK    | `… → VERDICT(block) → BLOCK → ARTIFACT/TOKEN → DONE` |
| Thin evidence     | `… → CLARIFICATION → DONE` (no VERDICT, no answer event) |
| Planner clarify   | `PLAN → CLARIFICATION → DONE` (retrieval + verifier skipped) |
| Responder failure | `… → ERROR → DONE` (no VERDICT, no answer event) |

**Invariants enforced by the test:**

1. `PLAN` is always first.
2. `DONE` is always last.
3. `TOOL_START` / `TOOL_END` events fall strictly between `PLAN` and `EVIDENCE`.
4. The reasoning `TOKEN` (`payload.stage="reasoning"`) — when present — falls strictly between `EVIDENCE` and the final `VERDICT`/`TOKEN`/`ARTIFACT`.
5. `DONE.payload.budget.stages[]` always contains entries for `planner`, `retrieval`, and `verifier` on the happy path (per-stage timings used by ThinkingTrail).

The reasoning `TOKEN` is the only non-final `TOKEN` event the reducer
needs to handle; it is routed to a dedicated `reasoning` part instead of
the answer body so the thinking trace doesn't bleed into the prose
shown to the user.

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
- **Renderer**: `mermaid.render()` — see `components/artifacts/ReactArtifact.tsx` (legacy) or the surviving Mermaid renderer post-Phase-4.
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
- **Legacy string-content for typed variants** — pre-Phase-4 rows persisted `calculator`/`configurator`/`card` as JSON-stringified strings. `web/store/history-hydrate.ts::parseMaybeJson` parses both shapes; follow its pattern when rehydrating elsewhere.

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
| Upload file size | ≤ 50 MB | Gateway `pipeline.py::upload_document` + frontend `InputBar.MAX_UPLOAD_BYTES` |
| Upload MIME | `application/pdf`, `text/plain`, `text/markdown`, `text/x-markdown`, `application/octet-stream` | Gateway + frontend `ACCEPTED_MIME_TYPES` |
| `question` (query) | non-empty after `.strip()` | `app/routers/sessions.py::orchestrator_stream_query` |
| `document_ids` (query) | non-empty list | Same |
| `session_id` / `document_id` / `job_id` | UUID v4 string | Postgres (hard — invalid formats leak as 500) |
| `reason_code` (failure report) | one of the 5 enum values or null | `FailureReportCreate` Pydantic model |
| `status` (failure report update) | one of `open \| triaged \| fixed` | `FailureReportUpdate` Pydantic model |
| `display_name` (session) | ≤ 60 chars after trim | Auto-truncated on upload auto-rename |

Pre-validate in the frontend where it's cheap; the backend enforces the same rules on the authoritative boundary.

---

## 13. Error cases

Every 4xx/5xx passes through `gateway/utils/errors.py::normalize_response_body` and arrives as `{"error": {"code": "...", "message": "..."}}`.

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
| `bad_gateway` | 502 | Gateway couldn't interpret app response (common with malformed SSE upstream) |

### Known gaps (document honestly, fix later)

- **Invalid UUIDs return `500 backend_error`** rather than `404 not_found`. Postgres rejects the UUID parse upstream of the handler. Separate ticket.
- **Pipeline `pipeline_error` events** carry backend exception messages in `error` — OK for dev, but consider sanitising for prod.
- **`GET /jobs/:id` returns `"id": null`** in the response body (other fields populate correctly). Handler field mapping bug — surfaced by end-to-end test 2026-04-17. The job does exist; the `id` field is just null on the way out. Clients should pass through the id they already have rather than read it from the response.

---

## 14. Rate limiting

**None today.** The gateway-refactor plan Phase 3 called out rate-limit as an optional slot that belongs here when added. Frontend should not assume a limit; backend does not advertise one.

---

## 15. Environments

| Env | Gateway | App | Notes |
|---|---|---|---|
| Local dev | `http://localhost:8000/api` | `http://localhost:8001` (internal) | `docs/dev-run.md` |
| Staging | — | — | Not provisioned |
| Production | — | — | Not provisioned |

There is no hosted deployment today. `docker-compose.yml` runs the infra services (Postgres / Redis / Weaviate) but not `app` or `gateway` — those run via `uv run uvicorn …` in separate shells. Phase 6 of the gateway-refactor plan covers adding Dockerfiles + compose entries.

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
| `POST /documents/:id/process` … `/embed` | — | (gateway-triggered only) | — | — |
| `GET /documents/:id` | — | inline in pipeline flow | `useDocumentStore` | `DocumentChips.tsx` |
| `GET /documents/:id/pages` | `lib/page-images.ts` | — | — | `PageViewer.tsx`, `SourceCard.tsx` |
| `POST /documents/:id/reset` | inline `fetch` | — | `useDocumentStore` | `DocumentChips.tsx` retry |
| `GET /jobs/:id`, `/jobs/:id/stream` | — | (legacy — no live caller) | — | — |
| `POST /failure-reports` | `apiClient.post` inline | — | — | `FeedbackButtons.tsx` |
| `GET /failure-reports`, `PATCH /:id` | — | (not called by UI today) | — | — |
| `GET /assets/**` | `lib/api/assets.ts::apiAssetUrl` | — | — | `PageViewer.tsx`, `MarkdownContent.tsx`, `ImageArtifact.tsx`, `SourceCard.tsx` |

**Rows with `—`** in "hook" but a populated "wrapper" column are called imperatively from components (not via SWR).

**Gateway-triggered-only rows** have no frontend caller by design — the frontend hits `process-stream` once, and the gateway orchestrator hits the five `/documents/:id/<phase>` endpoints in sequence.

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
| Sample Postman collection | `docs/postman/prox.postman_collection.json` + Quick Start §2 |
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

*End of API reference. Last updated alongside the gateway-refactor + backend-cleanup series (2026-04-17). When this page drifts, the Postman collection is the running proof of the current contract — compare against `docs/postman/prox.postman_collection.json`.*

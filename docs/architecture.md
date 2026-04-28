# System Architecture

Industra AI is a multi-session RAG system for technical PDF manuals. Each
session carries its own uploaded document(s); the app ingests and
indexes each PDF through a 5-phase pipeline, then answers questions
against that session's documents using hybrid retrieval + Claude
Haiku.

Multi-session gives data separation — not architectural complexity.
Every turn is: one question → one pipeline → one answer.

---

## System layers

```
Browser (Next.js 15, :3000)
   │   HTTPS  ·  X-API-Key  ·  SSE on stream endpoints
   ▼
App (FastAPI, :8000)
   │   Middleware: CORS · APIKey · request-log · error-envelope
   │   Routers:    sessions · documents · pipeline · jobs · failure_reports · health
   │   Services:   ingestion · retrieval · responder · claude · skills
   │
   ├── Postgres :5432   sessions · documents · jobs · pages · sections
   │                    · chunks(text_tsv) · session_queries · assets
   ├── Weaviate :8080   Chunks collection — HNSW cosine, 1024-dim
   ├── Redis    :6379   background job queue
   └── Disk             storage/documents/{doc_id}/
   │
   └── External: Anthropic Claude Haiku 4-5 · BGE-M3 (local)
```

One FastAPI process. All public routes under `/api/*`. Only
`GET /api/health` is unauthenticated.

---

## Port map

| Service | Port | Technology |
|---|---|---|
| Frontend | 3000 | Next.js 15 (App Router) |
| App | 8000 | FastAPI + Uvicorn |
| PostgreSQL | 5432 | PostgreSQL 17 |
| Redis | 6379 | Redis 8 Alpine |
| Weaviate | 8080 | Weaviate 1.36 HTTP |
| Weaviate gRPC | 50051 | Weaviate 1.36 gRPC |

---

## Frontend (Next.js 15)

- **Routes:** `/`, `/sessions/new`, `/sessions/[id]`
- **State:** Zustand stores — `session`, `conversation`, `documents`, `ui`
- **Hooks:** SWR for reads, custom hooks for SSE streams (`use-agent-stream`, `use-pipeline-stream`)
- **Key components:** `ConversationView`, `InputBar`, `DocumentChips`, `AnswerBlock`, `ArtifactRouter → {Mermaid, SvgDiagram, Calculator, Card, Table, Markdown}`, `SourcePanel`

---

## App middleware stack (outer → inner)

1. **CORSMiddleware** — `ALLOWED_ORIGINS` allow-list
2. **APIKeyMiddleware** — HMAC timing-safe compare; exempt `/api/health`
3. **Request logger** — JSON line per request
4. **Error-envelope handlers** — `HTTPException` → `{"error":{"code","message"}}`
5. **Routers** — mounted at `/api/*`

---

## Ingestion pipeline (per uploaded PDF)

Driven by `app/background.py` as an async background loop.
Five phases, each writing progress (0–100) to the `jobs` row and
emitting SSE events to the client.

```
PDF upload
  │  POST /api/sessions/{sid}/documents
  ▼
Phase 1 Parse         pdfplumber (text) + PyMuPDF (images)
                      → storage/documents/{id}/pages/page_NNN.json
                      → storage/documents/{id}/images/page_NNN_*.png
  ▼
Phase 2 Structure     5 async workers · Claude Haiku vision
                      → adds .structured{section_title, steps[], figures[], …}
                        to each page_NNN.json
  ▼
Phase 3 Reconstruct   group consecutive pages by section_title
                      → storage/documents/{id}/sections.json
  ▼
Phase 4 Chunk         4 chunk types (text / steps / figure / table)
                      → Postgres chunks(text_tsv) (trigger-maintained tsvector)
  ▼
Phase 5 Embed         BGE-M3 (local, 1024-dim)
                      → Weaviate Chunks collection
                      → document.status = "embedded" ✅
```

Status machine: `uploaded → parsing → ready → structuring → structured → reconstructing → reconstructed → chunking → chunked → embedding → embedded` (or `failed`).

SSE at `GET /api/sessions/{sid}/documents/{did}/process-stream` emits
`phase_start`, `phase_progress`, `phase_done`, `pipeline_done`, or
`pipeline_error`.

---

## Query pipeline (per user message)

Triggered by `POST /api/sessions/{sid}/query_stream`. One orchestrator
(`answer_turn`) plus 13 focused helper modules under `app/responder/`.
The orchestrator lives in `app/responder/turn.py`; intent detection,
evidence packing, normaliser runners, the strict R-5 contract guard,
safety overlay, and the Claude call pipeline are each their own module.

```
POST /api/sessions/{sid}/query_stream
   │
   ▼
router: load last-4-turn history from session_queries
   │
   ▼
responder.answer_turn(question, document_id, history)
   │
   ├── emit "plan" event (minimal metadata: skill used, intent hint)
   │
   ├── retrieve(question, document_id, top_k=10)     ──► hybrid RAG
   │   emit "evidence" event {chunks, pages, was_truncated}
   │
   ├── choose skill — regex routes to one of:
   │     safety.md   — safety / hazard / PPE queries
   │     diagram.md  — wiring / diagram / spatial questions
   │     default.md  — everything else
   │
   ├── claude.call_tool_use(system_prompt, user_message, submit_response_tool)
   │     ← one Claude Haiku call, returns {answer_text, citations,
   │       artifact_type, artifact_payload, confidence_band}
   │
   ├── normalise artifact_payload to canonical wire shape
   │
   ├── emit terminal event:
   │     artifact_type == "text"  → "token"    event with full answer_text
   │     otherwise                → "artifact" event with typed payload
   │
   └── emit "done"
         │
         ▼
router persists the turn to session_queries
```

---

## Hybrid retrieval (`app/retrieval/`)

Two parallel searches, RRF-merged:

| Stage | Source | Detail |
|---|---|---|
| Semantic | Weaviate `near_vector` | BGE-M3 encodes the question → 1024-dim query vector; top-20 by cosine similarity |
| Lexical | Postgres `text_tsv @@ to_tsquery` | Top-20 by BM25 (ts_rank_cd) |
| Merge | RRF | `score = 1/(60+sem_rank) + 1/(60+lex_rank)` |

Results are filtered by `document_id` so one session's answers are
scoped to that session's document.

Context is truncated to 32,000 characters before the Claude call;
lowest-ranked chunks drop first and `was_truncated` is set.

---

## Response contract

Claude's `tool_use` schema (`submit_response`) enforces the shape:

```
{
  "answer_text":      str,                 # markdown, [N] citation markers
  "citations":        [{page, section}],   # one per fact
  "artifact_type":    str,                 # see table below
  "artifact_payload": object | null,       # shape depends on artifact_type
  "confidence_band":  "high" | "medium" | "low",
  "safety_notes":     [str]
}
```

Artifact variants (`artifact.content` by `artifact_type`):

| `artifact_type` | `content` | Renderer |
|---|---|---|
| `text` | null / absent | `AnswerBlock` markdown |
| `flowchart` | Mermaid source string | `MermaidArtifact` |
| `diagram_structural` | Mermaid source string | `MermaidArtifact` |
| `diagram_spatial` | inline SVG string | `SvgDiagramRenderer` |
| `calculator` | typed object | `CalculatorArtifact` |
| `configurator` | typed object | `ConfiguratorArtifact` |
| `card` | `{title, rows[{label, value, unit?}]}` | `CardArtifact` |
| `table` | `{title?, columns[], rows[][]}` | `TableArtifact` |

---

## Persistence

### Postgres

| Table | Purpose |
|---|---|
| `sessions` | UUID, display_name, status, timestamps |
| `documents` | session_id FK, filename, status, storage_path, last_error |
| `jobs` | document_id FK, job_type, status, progress, error |
| `pages` | raw per-page records from Phase 1 |
| `sections` | reconstructed from Phase 3 |
| `chunks` | chunk_id, chunk_type, section_heading, page_number, text, text_tsv |
| `assets` | linked figures/image references |
| `session_queries` | question, answer, confidence, pages_cited, sections_cited, artifact, event_log, skill_used |
| `failure_reports` | user 👎 feedback |

`text_tsv` is a trigger-maintained tsvector — powers lexical search
without a separate indexer.

### Weaviate

One collection: `Chunks` with HNSW cosine index, 1024-dim BGE-M3
vectors keyed by `chunk_id`.

### Redis

Background job queue for the async ingestion loop.

### Disk — `storage/documents/{doc_id}/`

```
original.pdf
pages/
  page_001.json          # raw_text + .structured from Phase 2
  page_002.json
  ...
images/
  page_001_screenshot.png    # always present — 96 DPI full-page render
  page_001_img_001.png       # large crops (≥100×100 px)
  ...
sections.json          # from Phase 3
```

Served at `/api/assets/documents/{id}/...` via the app's StaticFiles mount.

---

## External services

| Service | Used by | Purpose |
|---|---|---|
| Anthropic API (Claude Haiku 4-5) | Phase 2 structuring · Responder | Vision page-structuring; tool_use structured answers |
| BGE-M3 (local) | Phase 5 embed · Query semantic search | 1024-dim dense vectors for chunk and query |

---

## Authentication

Every request carries `X-API-Key: <secret>` (injected by `lib/api.ts`).
`APIKeyMiddleware` performs an HMAC timing-safe compare against
`API_KEY_SECRET`. `GET /api/health` is the only public path. In dev
(`API_KEY_SECRET` unset), the middleware is bypassed.

---

## Session lifecycle

```
POST /api/sessions              → session_id
POST /api/sessions/{sid}/documents  → document_id + async job
GET  /api/sessions/{sid}/documents/{did}/process-stream  → phase SSE
POST /api/sessions/{sid}/query_stream   → answer SSE
GET  /api/sessions/{sid}/queries        → history
DELETE /api/sessions/{sid}              → cascade-drops documents, jobs, chunks
```

Sessions are isolated by the `session_id` FK on every persisted table.

# System Architecture

Prox is a multimodal hybrid RAG system for technical PDF manuals. A user uploads a PDF, the system ingests and indexes it through a 5-phase pipeline, then answers natural-language questions using a combination of semantic vector search, lexical full-text search, and Claude AI.

---

## System Layers (Top → Bottom)

```
Browser (Next.js 15 — port 3000)
         ↓  HTTP / SSE  —  X-API-Key header
App (FastAPI — port 8000)
         ↓  reads / writes
PostgreSQL :5432 · Weaviate :8080 · Redis :6379 · Local Disk
         ↓  external calls
Anthropic API (Claude Haiku 4-5) · BGE-M3 (local embedding model)
```

The app is one FastAPI process. All public routes live under `/api/*`;
`GET /api/health` is the only unauthenticated path. CORS, API-key auth,
request logging, and error-envelope normalisation are middleware on
this single process — there is no separate gateway/BFF layer.

---

## Port Map

| Service | Port | Technology |
|---|---|---|
| Frontend | 3000 | Next.js 15 (App Router) |
| App | 8000 | FastAPI + Uvicorn |
| PostgreSQL | 5432 | PostgreSQL 17 |
| Redis | 6379 | Redis 8 Alpine |
| Weaviate | 8080 | Weaviate 1.36 HTTP |
| Weaviate gRPC | 50051 | Weaviate 1.36 gRPC |

---

## Layer 1 — Browser (Next.js 15, port 3000)

### Routing `/app`

| Route | Purpose |
|---|---|
| `/` | `proxy.ts` middleware reads `prox_session_id` cookie → redirects to `/sessions/{id}` or `/sessions/new` |
| `/sessions/new` | Empty chat, creates a new session on first message |
| `/sessions/[id]` | Main chat view for a specific session |

### State Management — Zustand Stores

| Store | What it holds |
|---|---|
| `session.ts` | Current session ID; writes cookie + localStorage on change |
| `conversation.ts` | Chat message entries, `loadedSessionId` (drives skeleton vs empty-state logic) |
| `documents.ts` | Uploaded docs list, per-doc job progress, `processingDocumentId` |
| `ui.ts` | Sidebar open/close, global error banner, panel visibility |

### Components

**Shell** — persistent chrome around every session page

| Component | Purpose |
|---|---|
| `Header` | Top navigation bar |
| `SessionSidebar` | List of past sessions, create new button |
| `HistoryView` | Collapsible query history panel |

**Conversation** — the main chat area

| Component | Purpose |
|---|---|
| `ConversationView` | Root container; wires all conversation sub-components |
| `ConversationThread` | Scrollable message list; shows `ThreadSkeleton` while history loads, `EmptyState` when loaded with no messages. Loading state is derived synchronously from `loadedSessionId !== params.id` — no useEffect lag |
| `InputBar` | Textarea + upload button + send |
| `DocumentChips` | Compact status strip above the textarea; one chip per doc showing live status (Queued → Parsing → Structuring → Chunking → Embedding → Indexed); includes Re-index button for docs in resettable states |
| `MessageGroup` | Groups a question + its answer together |
| `QuestionBubble` | Renders the user's question |
| `AnswerBlock` | Renders Claude's answer with markdown, sources toggle, and optional artifact |
| `ThreadSkeleton` | Pulse skeleton shown while session history is loading |
| `EmptyState` | Shown after history loads with no entries |

**Artifacts** — interactive outputs embedded in answers

| Component | Purpose |
|---|---|
| `ArtifactRouter` | Decides which renderer to use based on `artifact.type` |
| `MermaidArtifact` | Renders Mermaid flowcharts and diagrams |
| `ReactArtifact` | Executes sandboxed JSX components |
| `CardArtifact` | Renders structured key-value cards or tables |
| `ImageArtifact` | Renders image assets |

**Sources**

| Component | Purpose |
|---|---|
| `SourcePanel` | Expandable drawer showing all retrieved chunks |
| `SourceCard` | One card per chunk: section heading, page number, relevance score, excerpt |

**UI Primitives** (Shadcn/ui)
Button, Card, Input, Dialog, Badge, Alert, Skeleton, Progress, Tooltip, ScrollArea, Separator, GlobalErrorBanner

### SWR Data-Fetching Hooks

| Hook | What it fetches |
|---|---|
| `use-session` | Single session metadata (name, status, document list) |
| `use-sessions` | Full sessions list for the sidebar |
| `use-session-queries` | Past query/answer pairs for the history panel |
| `use-health` | Service health statuses, polled periodically |
| `use-pipeline-stream` | Opens SSE connection to ingestion pipeline; drives `documents` store job progress in real time |
| `use-query-stream` | Opens SSE connection to the chat query endpoint; streams answer tokens into `conversation` store |

### Library `/lib`

| File | Purpose |
|---|---|
| `api.ts` | Typed fetch wrapper; injects `X-API-Key` header on every request |
| `api/sessions.ts` | Session CRUD methods |
| `api/assets.ts` | Asset download helpers |
| `types.ts` | Shared TypeScript interfaces (Session, Document, Job, QueryEntry, Artifact) |
| `env.ts` | `NEXT_PUBLIC_API_URL` and `NEXT_PUBLIC_API_KEY` access |
| `swr-config.tsx` | Global SWR provider with deduplication and retry config |
| `session-name.ts` | Derives a human-readable session name from the first query |

---

## Layer 2 — App (FastAPI, port 8000)

All business logic lives in one process. The app owns the public
boundary directly — authenticates, logs, and serves.

### Middleware Stack (outermost → innermost)

```
1. CORSMiddleware
   Allows: http://localhost:3000, credentials: true, all methods and headers

2. APIKeyMiddleware  (app/middleware/api_key.py)
   Checks X-API-Key header using hmac timing-safe comparison
   Exempt path: GET /api/health
   Dev mode: bypassed when API_KEY_SECRET is unset

3. Request Logger
   Logs JSON per request: method · path · status · duration_ms

4. Error-envelope handlers  (app/utils/errors.py)
   Normalises HTTPException + 404 + validation errors to
   {"error": {"code": ..., "message": ...}} per docs/api.md §5

5. Routers (all mounted under /api)
```

### Routers

| Router | Key Endpoints |
|---|---|
| `health.py` | `GET /api/health` — probes PostgreSQL, Redis, Weaviate; returns per-service status |
| `sessions.py` | `POST /sessions`, `GET /sessions/{id}`, `DELETE /sessions/{id}`, `GET /sessions/{id}/stream` (SSE chat answer) |
| `documents.py` | `POST /sessions/{id}/documents` (upload), `POST /documents/{id}/reset` (re-index), `DELETE /documents/{id}` |
| `pipeline.py` | `GET /sessions/{id}/documents/{docId}/process-stream` (SSE ingestion progress) |
| `jobs.py` | `GET /jobs/{id}` — poll job status and progress integer |

---

### Ingestion Pipeline (Phase 1 → 5)

Every uploaded document passes through five phases in sequence, driven by `job_runner.py` as an async background task. Progress (0–100) is written to the `jobs` table and streamed to the browser via SSE so `DocumentChips` updates in real time.

---

#### Phase 1 — Parse (`orchestrator.py`)

Coordinator that runs text and image extraction then assembles per-page JSON files to disk.

**Text extraction** (`text_extractor.py`)
- Uses **pdfplumber** (not PyMuPDF) for layout-aware text positioning
- Records `raw_text`, `extraction_failed`, `char_count` per page

**Image extraction** (`image_extractor.py`)
- Uses **PyMuPDF (fitz)**
- Always renders a full-page **screenshot at 96 DPI** → `page_NNN_screenshot.png`
  - Gives Claude spatial context: heading positions, text flow, where diagrams sit relative to steps and captions
  - Always populated — never null after successful extraction
- Also extracts **large embedded image crops** → `page_NNN_img_MMM.png`
  - Threshold: width ≥ 100px AND height ≥ 100px
  - Gives Claude high-res detail: pin labels, wire gauges, part numbers, small text inside diagrams
- Discards junk objects: bullets (8×8px), border rules (600×3px), header logos (120×40px)
- MuPDF C-level stderr suppressed via `os.dup2` (not `redirect_stderr` — MuPDF writes to fd 2 directly, bypassing Python)

Output written to `storage/documents/{id}/pages/page_NNN.json`:

```
page_number
raw_text
text_extraction_failed
char_count
image_paths        → list of large crop API URLs (empty if no real diagrams found)
screenshot_path    → always a string, never null
```

---

#### Phase 2 — Structure (`structuring_orchestrator.py` + `page_structurer.py`)

5 async workers process pages in parallel. Each page is sent to **Claude Haiku** (vision).

**Multi-image input strategy:**
- Image block 0 — full-page screenshot → Claude uses for layout context and spatial understanding
- Image blocks 1+ — large crop(s) → Claude uses for fine detail (labels, specs, tolerances)
- Text block — raw text + page number + instruction (always last)

The system prompt explicitly instructs Claude:
> First image = layout context. Subsequent images = high-res detail crops.
> Cross-reference both sources when filling the figures array.

**Retry strategy:**
- Rate limit (429): exponential backoff 2s / 4s / 8s, up to 3 attempts
- Invalid JSON response: one correction prompt retry
- Other API errors: one 3s retry
- All retries exhausted: `parse_failed=True` with safe defaults returned

Output — `structured` key added to `page_NNN.json`:

```
section_title
is_new_section
continues_previous
steps[]              → verbatim procedural steps, each as a separate string
figures[]            → figure_id, description, labels[]
has_table
table_description
page_type            → cover | toc | safety | specs | procedural | tips | maintenance | parts | warranty | other
parse_failed
model                → "claude-haiku-4-5"
```

---

#### Phase 3 — Reconstruct (`reconstruction_orchestrator.py` + `section_reconstructor.py`)

Walks all pages in order. Groups consecutive pages sharing the same `section_title` into `Section` objects with start/end page ranges. Output written to `storage/documents/{id}/sections.json`.

---

#### Phase 4 — Chunk (`chunking_orchestrator.py` + `chunker.py`)

Reads sections + page JSONs. Produces four chunk types per page:

| Type | Source | Size / Rule |
|---|---|---|
| `text` | `raw_text` | Max 3,200 chars with 200-char overlap; split into multiple chunks if longer |
| `steps` | `structured.steps[]` | All steps joined into one chunk |
| `figure` | `structured.figures[]` | Caption + all labels joined per figure |
| `table` | `structured.table_description` | Single chunk per table |

Each chunk stored in PostgreSQL `chunks` table:
`chunk_id · document_id · chunk_type · section_heading · page_number · text · text_tsv`

`text_tsv` is a `tsvector` column updated by trigger — powers the lexical BM25 search in retrieval.

---

#### Phase 5 — Embed (`embedding_orchestrator.py`)

Reads all chunks from PostgreSQL. Runs each chunk text through **BGE-M3** (local inference, 1024-dimensional dense vectors). Stores:
- Vectors in **Weaviate** `Chunks` collection (HNSW index, cosine distance)
- Reference in PostgreSQL `embeddings` table
- Document status updated to `embedded` ✅

---

### Query / RAG Pipeline

Triggered on every user message via `GET /sessions/{id}/stream` (SSE).

---

#### Step 1 — Hybrid Retrieval (`retrieval/hybrid.py`, `semantic.py`, `lexical.py`)

Two searches run in parallel:

**Semantic search** (`semantic.py`)
- BGE-M3 encodes the user's question → 1024-dim query vector
- Weaviate `near_vector` → top-20 chunks by cosine similarity

**Lexical search** (`lexical.py`)
- Question tokenised → PostgreSQL `text_tsv @@ to_tsquery`
- Top-20 chunks by BM25 rank

**RRF merge** (`hybrid.py`)
```
score(chunk) = 1 / (60 + semantic_rank) + 1 / (60 + lexical_rank)
```
Chunks appearing in both lists are rewarded. Sorted by RRF score descending. Metadata taken from the semantic hit when a chunk appears in both.

---

#### Step 2 — Context Builder (`context_builder.py`)

Transforms raw retrieval results into a formatted context string for Claude:

| Step | Rule |
|---|---|
| Filter | Drop chunks with RRF score < 0.005 or text length < 30 chars |
| Dedup | Max 20 chunks per section heading |
| Sort | Best section first (highest max RRF in that section); within a section sort by −rrf_score descending (not page_number — page ordering caused cover/TOC pages to crowd out high-relevance spec pages) |
| Budget | Truncate at 32,000 chars total; set `was_truncated=True` if over |
| Format | `## Section (Pages X–Y)` headers + chunk text blocks |

---

#### Step 3 — Answerer (`answerer.py`)

Sends formatted context + user question to **Claude Haiku** using `tool_use` (structured output schema).

Returns:
```
answer_text
confidence
pages_cited[]
artifact_hint
```

System prompt rules:
- Use all relevant information present in the context
- Give the best partial answer when context is partial
- Never invent values or steps not present in the context
- Only say the manual lacks information if the context contains nothing relevant at all

---

#### Step 4 — Output Classifier (`output_classifier.py`)

Decides if the answer warrants a rich artifact or plain markdown, based on `artifact_hint` from the answerer and content analysis.

---

#### Step 5 — Artifact Generator (`artifact_generator.py`)

If the classifier returns a type, generates one of:

| Artifact type | When generated |
|---|---|
| `MermaidArtifact` | Answer describes a process, flow, wiring, or diagram |
| `ReactArtifact` | Answer benefits from an interactive calculator or live component |
| `CardArtifact` | Answer is a structured spec table, settings list, or comparison |
| `ImageArtifact` | Answer references a stored image asset |

All results streamed back to the browser as SSE events.

---

#### Step 5a — Phase Z DiagramSpec layer (`_extractors/`, `output_agent.build_*_spec`)

Task-specific diagram skills (`diagram_connection.md`, `diagram_setup.md`, `diagram_technique.md`) insert a **deterministic spec layer** between evidence and Claude:

```
Evidence  →  Extractor stack (pattern / keyword / anchor)  →  combine_extractions
             │
             ▼
          DiagramSpec (ConnectionSpec | SetupSpec | TechniqueSpec)
             │
             ▼
          validate_spec()   ← hard gate: completeness + consistency + grounding
             │
             ▼
          Confidence ladder (responder):
             • ≥ 0.7  → render with spec (normal)
             • [0.4, 0.7) → render + degraded badge
             • < 0.4  → fallback skill (diagram_structural.md / diagram_spatial.md)
             │
             ▼
          Claude renders Mermaid / SVG FROM the spec — not free-form
             │
             ▼
          Verifier: _validate_spec_grounding + _validate_semantic_correctness
             │
             ▼
          Z-8 targeted retry on Z-7 reason codes
```

Key properties:

- **Every spec field carries a `GroundingRef`** — unanchored specs can't reach Claude.
- **`Response.diagram_spec` + `Response.degraded`** ride on the turn result; orchestrator surfaces them as `artifact.degraded` + `artifact.spec_summary` on the SSE event.
- **Feature-flagged** — three skill flags + three reliability flags, all default off.
- **No new agents, no new pipeline stages** — the spec layer fits inside `output_agent.py` + `responder.py` + `verifier_agent.py`.

Source-of-truth references: `app/schemas/diagram_spec.py` (Pydantic spec), `app/agents/_extractors/` (extractor stack), `docs/web-refactor-plan-v4.md §17.9` (phase plan).

---

### Job Runner (`job_runner.py`)

Async background task loop. Picks up pending jobs from the `jobs` table, runs the appropriate ingestion phase function, writes progress (0–100) back to the DB on each callback, and emits SSE events so the browser's `DocumentChips` updates in real time. Handles phase errors without crashing — marks the job `failed` and records `last_error` in the `documents` table.

---

## Layer 3 — Databases & Storage

### PostgreSQL (port 5432)

| Table | Purpose |
|---|---|
| `sessions` | UUID, display_name, status, created_at, updated_at |
| `documents` | UUID, session_id FK, filename, mime_type, status, storage_path, last_error |
| `jobs` | UUID, document_id FK, job_type, status, progress 0–100, message, error |
| `chunks` | chunk_id, document_id, chunk_type, section_heading, page_number, text, text_tsv |
| `pages` | Raw page records from Phase 1 |
| `sections` | Reconstructed section objects from Phase 3 |
| `assets` | Linked assets (figures, image references) |
| `session_queries` | Query history: question, answer, confidence, pages_cited |

`text_tsv` on `chunks` is a `tsvector` maintained by a DB trigger — enables lexical BM25 search without a separate search engine.

### Weaviate (port 8080)

Single collection: `Chunks`

| Property | Type | Notes |
|---|---|---|
| `chunk_id` | text | Maps back to PostgreSQL chunk record |
| `document_id` | text | Used for delete-by-document on re-index |
| `chunk_type` | text | text / steps / figure / table |
| `section_heading` | text | |
| `page_number` | int | |
| `text` | text | Returned in search results |
| `image_path` | text | Nullable — figure chunks only |

Vector index: HNSW, cosine distance, 1024 dimensions. No built-in vectorizer — vectors supplied manually from BGE-M3.

### Redis (port 6379)

- Job queue for background ingestion tasks
- Agent-layer caches (intent / retrieval / rerank / verdict) when `AGENT_CACHE_ENABLED=1`

### Local Disk (`storage/documents/{doc_id}/`)

```
original.pdf
pages/
  page_001.json          raw_text + structured (added by Phase 2)
  page_002.json
  ...
images/
  page_001_screenshot.png    always present — full-page 96 DPI render
  page_001_img_001.png       only if large embedded image found (≥ 100×100 px)
  page_002_screenshot.png
  ...
sections.json              written by Phase 3
```

---

## Layer 4 — External Services

| Service | Used by | Purpose |
|---|---|---|
| **Anthropic API** (Claude Haiku 4-5) | Phase 2 structuring, Answerer | Vision-based page structuring; tool_use structured chat answers |
| **BGE-M3** (local model) | Phase 5 embedding, Retrieval semantic search | Generates 1024-dim dense vectors for chunk indexing and query encoding |

---

## Authentication Flow

Every browser request includes an `X-API-Key: {secret}` header (injected by `lib/api.ts`). The app's `APIKeyMiddleware` performs a timing-safe HMAC comparison against `API_KEY_SECRET`. `GET /api/health` is the only public path. In development when `API_KEY_SECRET` is unset, the middleware is bypassed entirely.

---

## Document Status Lifecycle

```
uploaded
  → parsing       (Phase 1 in progress)
  → ready         (Phase 1 complete — or after POST /documents/{id}/reset)
  → structuring   (Phase 2 in progress)
  → structured    (Phase 2 complete)
  → reconstructing (Phase 3 in progress)
  → reconstructed  (Phase 3 complete)
  → chunking      (Phase 4 in progress)
  → chunked       (Phase 4 complete)
  → embedding     (Phase 5 in progress)
  → embedded ✅   (fully indexed, queryable)
  → failed ❌     (any phase error)
```

Resettable statuses (Re-index button visible): `embedded`, `failed`, `structured`, `reconstructed`, `chunked`
Blocked statuses (Re-index button hidden): `parsing`, `structuring`, `reconstructing`, `chunking`, `embedding`

`POST /documents/{id}/reset` → sets status back to `ready`, clears `last_error`, triggers Phase 2–5 re-run via pipeline stream.

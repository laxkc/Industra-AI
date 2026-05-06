# Industra AI

Multimodal RAG agent for the [Vulcan OmniPro 220](https://www.harborfreight.com/omnipro-220-industrial-multiprocess-welder-with-120240v-input-57812.html) welder owner's manual. Ask any question; get a cited answer, a diagram, a calculator, or a decision tree — whichever the question deserves.

![Industra AI demo](media/industria-ai.gif)

## What it does

- **Citation-grounded answers** — every claim links to the manual page (e.g. *"duty cycle at 200 A on 240 V is 25% — page 18"*).
- **Typed artifacts** — hand-drawn SVG diagrams, Mermaid flowcharts, interactive calculators, multi-input configurators, spec tables.
- **Per-session memory** — *"I have the 240V model, prefer compact answers"* is remembered across follow-up turns (via Anthropic's official Memory tool).
- **Three-layer fallback** — every query returns *something*, even when the model + memory loop both fail.

## Prerequisites

- **Docker** (Compose v2) — runs Postgres, Redis, Weaviate, and Weaviate's vectorizer sidecar
- **Node.js 20+** — Next.js 16 requirement
- **uv** — Python package manager. Install: `curl -LsSf https://astral.sh/uv/install.sh | sh`
- **Anthropic API key** — get one at [console.anthropic.com](https://console.anthropic.com)

## Quickstart

Two minutes from clone to chat.

```bash
git clone <your-fork>
cd prox-challenge

# 1. Set your Anthropic key
cp .env.example .env
# then edit .env: paste ANTHROPIC_API_KEY=sk-ant-...

# 2. Start Postgres + Redis + Weaviate (+ model2vec sidecar)
docker compose up -d

# 3. Backend (FastAPI on :8000)
uv sync
uv run uvicorn app.main:app --reload --port 8000

# 4. Frontend (Next.js on :3000) — in a second terminal
cd web && npm install && npm run dev
```

Open [http://localhost:3000](http://localhost:3000), upload `files/owner-manual.pdf`, wait for the 5-phase ingestion to complete, then ask a question.

## What to ask

One of nine intents routes every turn to a specialised skill. Example prompts:

| Intent | Example | Output |
|---|---|---|
| **setup** | "How do I set up MIG welding?" | Ordered steps |
| **question** | "What's the duty cycle at 200 A on 240 V?" | Text + citation |
| **calculator** | "Build me a duty cycle calculator" | Interactive calculator |
| **configurator** | "Pick settings for MIG, mild steel, 1/4 inch" | Multi-input picker |
| **diagram** | "Which socket does the ground clamp go in for TIG?" | Hand-drawn SVG |
| **flowchart** | "Decision tree for wire feed problems" | Mermaid flowchart |
| **troubleshooting** | "My welder won't strike an arc" | Diagnostic steps |
| **safety** | "PPE requirements for welding" | Cite-heavy cautious answer |
| **clarify** | Ambiguous input | 2–3 clarifying questions |

## Query lifecycle

Every turn streams as SSE. You'll see this sequence in the network inspector:

```
plan        → intent classified, skill selected
evidence    → retrieval hits (page · section · snippet)
token       → answer text, streaming
artifact    → typed payload (svg / mermaid / calculator / …)
suggestions → follow-up prompt chips
done        → turn complete
```

Errors emit an `error` event (with a structured `code` + `reason`) followed by `done`.

## Architecture

```
┌────────────┐   :3000                ┌──────────────┐
│  Next.js   │ ─────────────────────▶ │     App      │
│  (browser) │    /api/**  :8000      │   (FastAPI)  │
└────────────┘                        └──────┬───────┘
                                             │
                  ┌──────────────────────────┼───────────────────────────┐
                  │                          │                           │
                  ▼                          ▼                           ▼
      ┌───────────────────────┐   ┌──────────────────┐      ┌──────────────────────┐
      │ Ingestion pipeline    │   │ Responder (turn) │      │ Per-session storage  │
      │ parse → structure     │   │ skill dispatch   │      │ storage/memories/    │
      │ → reconstruct → chunk │   │ three-layer      │      │ storage/documents/   │
      │ → embed               │   │ fallback ladder  │      │                      │
      └──────────┬────────────┘   └─────────┬────────┘      └──────────────────────┘
                 │                          │
                 ▼                          ▼
     Postgres · Weaviate · Redis      Anthropic API (Claude)
```

- **Hybrid retrieval** — BGE-M3 dense vectors (Weaviate) + Postgres BM25, merged via Reciprocal Rank Fusion.
- **Single responder** — one Claude call per turn, structured `tool_use` output, one skill prompt per intent.
- **SSE-streamed turns** — reducer-based state in the browser; memory tool runs under the responder when `MEMORY_TOOL_ENABLED=1`.

Full topology + data flow: [`docs/architecture.md`](docs/architecture.md).

## Reliability model

Three layers, every query reaches one of them:

```
Layer 1 — Claude + memory tool loop           (primary path)
Layer 2 — Claude without memory               (retry on loop failure)
Layer 3 — Templated fallback (pure code)      (retrieval bullets + apology)
```

Plus two boot-time guards in the ingestion pipeline:

- **Idempotency guard** — duplicate `/process-stream` requests attach to the running job instead of spawning a second one.
- **Zombie reaper** — on startup, any `queued`/`running` job whose `updated_at` is older than 2 minutes is flipped to `failed`. Safe across server restarts.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | — | Required |
| `ANTHROPIC_MODEL` | `claude-haiku-4-5-20251001` | Override responder + ingestion model |
| `INGEST_MAX_WORKERS` | `2` | Concurrent Claude vision calls during ingest |
| `API_KEY_SECRET` | unset | Enable `X-API-Key` auth in prod |
| `ALLOWED_ORIGINS` | localhost dev | CORS allowlist (comma-separated) |
| `MEMORY_TOOL_ENABLED` | `0` | Register Anthropic's Memory tool on the responder |
| `SESSION_MEMORY_READ_ENABLED` | `1` | Allow memory `view` when the master flag is on |
| `SESSION_MEMORY_WRITE_ENABLED` | `1` | Allow memory writes when the master flag is on |
| `SAFETY_OVERLAY_ENABLED` | `1` | Append safety notes to setup / troubleshooting turns |
| `SVG_NORMALISER_ENABLED` | `0` | Repair malformed SVG before render |
| `MERMAID_NORMALISER_ENABLED` | `0` | Repair malformed Mermaid before render |
| `DATABASE_URL` | `postgresql://postgres:postgres@localhost:5432/prox` | Postgres DSN |
| `REDIS_URL` | `redis://localhost:6379` | Redis URL |
| `WEAVIATE_URL` | `http://localhost:8080` | Weaviate endpoint |

## Project layout

```
app/                FastAPI backend, normalisers, top-level systems
  responder/        Per-turn engine — orchestrator + intent · evidence · contract · safety · …
  artifact/         Output-shape normaliser — shape · normalise · calculator
  claude/           Anthropic SDK boundary — client + memory tool
  ingestion/        5-phase PDF pipeline (parse → structure → reconstruct → chunk → embed)
  retrieval/        Hybrid search (Weaviate + Postgres + RRF)
  routers/          HTTP + SSE endpoints
  schemas/          Pydantic request/response contracts
  skills/           Markdown skill prompts (one per intent)
  rate_limit.py     Shared 429 circuit breaker for Claude calls
web/                Next.js 15 frontend, shadcn UI, conversation reducer
docs/               Architecture, API contract, dev-run guide, Postman collection
tests/              381 backend tests (pytest)
files/              Sample manuals (Vulcan OmniPro 220 owner's manual + quick-start)
storage/
  documents/        Uploaded PDFs + extracted page images
  memories/         Per-session memory tool directory
docker-compose.yml  Postgres + Redis + Weaviate (+ model2vec sidecar)
```

## Testing

```bash
uv run pytest              # 381 backend tests
cd web && npm test         # 543 frontend tests
cd web && npx playwright test   # end-to-end
```

## Documentation

| Doc | What it covers |
|---|---|
| [`docs/architecture.md`](docs/architecture.md) | System layers, request flow, persistence layout |
| [`docs/api.md`](docs/api.md) | HTTP + SSE contract, wire shapes, error taxonomy, example flows |
| [`docs/dev-run.md`](docs/dev-run.md) | How to start the stack locally |
| [`docs/postman/`](docs/postman/) | Postman collection + environment for poking the API |

## Tech stack

| Layer | Choice |
|---|---|
| Backend | FastAPI · Anthropic Python SDK (memory tool, tool-use loop) |
| Embeddings | BGE-M3 (1024-dim, local) |
| Vector store | Weaviate 1.36 |
| Lexical search | Postgres `tsvector` |
| Frontend | Next.js 15 · React · shadcn/ui · Mermaid 11 · zustand |
| Diagrams | Hand-drawn SVG (zoom/pan via viewBox) + Mermaid for flowcharts |
| Tests | pytest (381) · jest (543) · playwright |

## Known behaviors

- **First-time ingest of a 48-page PDF takes 2–3 minutes** on Haiku Tier 1. Each page is sent to Claude vision; concurrency is capped at `INGEST_MAX_WORKERS=2` to stay within the 50K ITPM bucket.
- **429 `Too Many Requests` lines in the log are pacing signals, not failures.** The Anthropic SDK respects the `Retry-After` header and retries transparently. Ingest will complete; the end-to-end 429 cascade that existed earlier is gone.
- **Interrupting the server mid-ingest is safe.** The zombie reaper retires the abandoned job on the next startup; re-opening `/process-stream` resumes from the document's last committed phase.
- **Tier 2 Anthropic eliminates all visible 429s** at the current concurrency. Tier 1 works, it just paces.
- **Empty retrieval falls through to the template fallback** — user sees a "manual doesn't cover this" message with the closest bullets instead of an error.

## Background

Built for a Prox founding-engineer challenge. The Vulcan OmniPro 220 manual is 48 pages of dense technical content that nobody reads cover-to-cover — this agent makes it queryable.

# API Contract — Phase 0 Inventory

Single source of truth for the public HTTP surface the UI depends on.
Compiled from a sweep of `web/` on 2026-04-17.
This table drives the gateway refactor (see `docs/gateway-refactor-plan.md`
for context). The axiom driving the work: **server is the truth,
frontend is state, gateway is the contract.**

## Base URL

- Public base: `NEXT_PUBLIC_API_BASE_URL`, default `http://localhost:8000/api`
- Frontend assumes every path in this doc is joined under that base.
- Exception (anomaly, see below): `FeedbackButtons.tsx` uses a same-origin
  relative `/api/failure-reports`, which does not currently land on any
  handler — tracked as bug #FE-1.

## Endpoint inventory

Legend for **Disp** column (gateway refactor disposition):
- `forward` — catch-all proxy is sufficient, no logic
- `enrich` — gateway fans out / merges / caches
- `sse-forward` — streaming passthrough, must not buffer
- `static-forward` — static bytes, stream not buffer

Legend for **App** column (backend route exists today):
- `yes` — present in `app/routers/`
- `no` — missing in `app/`
- `reshape` — present but wire shape differs from what UI expects

Legend for **GW** column (gateway route exists today):
- `yes` — dedicated route in `gateway/routers/`
- `proxy` — would be served by `gateway/routers/proxy.py` catch-all
- `no` — not implemented, would 404 through gateway today

| # | Method | Path | Caller(s) | App | GW | Disp |
|---|---|---|---|---|---|---|
| 1 | GET | `/health` | `hooks/use-health.ts` | yes | yes | forward |
| 2 | GET | `/sessions?limit=…` | `hooks/use-sessions.ts`, `lib/api.ts:listSessions` | yes | yes | forward |
| 3 | POST | `/sessions` | `lib/api/sessions.ts:createSession`, `lib/api.ts:createSession` | yes | yes | forward |
| 4 | GET | `/sessions/latest` | `lib/api.ts:getLatestSession` | yes | yes | forward |
| 5 | GET | `/sessions/{id}` | `hooks/use-session.ts`, `lib/api/sessions.ts:loadSessionFromStorage`, `lib/api.ts:getSession` | yes | yes (enriched) | enrich |
| 6 | DELETE | `/sessions/{id}` | `lib/api/sessions.ts:deleteSession` | yes | proxy | forward |
| 7 | GET | `/sessions/{id}/documents` | `lib/api.ts:listSessionDocuments` | yes | yes | forward |
| 8 | POST | `/sessions/{id}/documents` (multipart) | `lib/api/sessions.ts:uploadDocument`, `lib/api.ts:uploadSessionDocument` | yes | proxy | forward (multipart) |
| 9 | GET | `/sessions/{id}/queries` | `hooks/use-session-queries.ts` | yes (Phase-5 shape: `query_id`, typed `artifact`) | proxy | forward or reshape (see §Notes) |
| 10 | POST | `/sessions/{id}/query_stream` (SSE) | `hooks/use-agent-stream.ts:126` | yes (Phase-3 agent stream) | no | sse-forward |
| 11 | POST | `/sessions/{id}/query` | `lib/api.ts:querySession` (legacy path) | yes | yes (fans to `/query/stream` per gateway comment) | legacy — delete |
| 12 | GET | `/jobs/{id}` | `lib/api.ts:getJob` | yes | proxy | forward |
| 13 | GET | `/jobs/{id}/stream` (SSE) | `lib/api.ts:watchJob` | yes | proxy | sse-forward |
| 14 | GET | `/sessions/{id}/documents/{id}/process-stream` (SSE) | `hooks/use-pipeline-stream.ts:37`, `lib/api.ts:streamPipeline` | yes | yes | sse-forward |
| 15 | GET | `/documents/{id}` | `lib/api.ts:getDocument` | yes | proxy | forward |
| 16 | POST | `/documents/{id}/process` | `lib/api.ts:processDocument` | yes | proxy | forward |
| 17 | POST | `/documents/{id}/structure` | `lib/api.ts:structureDocument` | yes | proxy | forward |
| 18 | POST | `/documents/{id}/reconstruct` | `lib/api.ts:reconstructDocument` | yes | proxy | forward |
| 19 | POST | `/documents/{id}/chunk` | `lib/api.ts:chunkDocument` | yes | proxy | forward |
| 20 | POST | `/documents/{id}/embed` | `lib/api.ts:embedDocument` | yes | proxy | forward |
| 21 | POST | `/documents/{id}/reset` | `components/conversation/DocumentChips.tsx:70` | yes | proxy | forward |
| 22 | POST | `/failure-reports` | `components/conversation/FeedbackButtons.tsx:52` **(bug #FE-1: relative URL, not joined to base)** | yes (Phase 5, new) | no | forward |
| 23 | GET | `/failure-reports` | (not called by UI today, route exists) | yes | no | forward |
| 24 | PATCH | `/failure-reports/{id}` | (not called by UI today, route exists) | yes | no | forward |
| 25 | GET | `/assets/**` | Next image component via `next.config.ts` `remotePatterns` | yes (static mount at `/api/assets`) | no | static-forward |

## Observations

### 1. Nothing is called via the gateway's dedicated routes today
The frontend hits `:8000/api/*`. `app/main.py` mounts at `/api` and
enables CORS for `:3000`, so it answers directly. The gateway's
dedicated routes (health, sessions, pipeline, query) are uncovered by
the live UI — gateway is dead code in the current setup.

### 2. Gateway routes that exist are broken against the current `app/`
`gateway/routers/sessions.py:31` hits `{BACKEND_URL}/sessions/{id}`
with no `/api` prefix, but `app/` serves at `/api/sessions/{id}`.
Every dedicated gateway route has this mismatch. Fixable in Phase 1
once we pick Option A (app drops `/api` internally) or Option B
(gateway prepends `/api` when forwarding).

### 3. `app/` has endpoints the gateway has no dedicated handler for
The Phase-3/4/5 additions (`/sessions/{id}/query_stream`,
`/failure-reports`, `/jobs/{id}/stream`, the new `/queries` shape)
only exist in `app/`. If we enable the gateway catch-all, all four
will "just work" as forwards — no gateway code needed for parity. We
only add dedicated gateway routes where reshape/enrich/cache is
valuable.

### 4. SSE endpoints are the risk concentration
Three SSE routes (rows 10, 13, 14) carry 100% of the streaming UX:
agent answers, job progress, and document pipeline progress. Proxy
buffering at any layer breaks all of them silently — the UI will just
spin. `gateway/routers/proxy.py:42-59` already detects
`text/event-stream` and streams chunk-by-chunk with
`X-Accel-Buffering: no`. That code is correct on paper but untested
against the refactored backend.

### 5. Frontend has two API clients (legacy + modern)
- Modern: `lib/api/sessions.ts` + shared `apiClient` (axios)
- Legacy: `lib/api.ts` — plain `fetch`, custom headers, still live
Rows 1, 2, 3, 4, 7, 11, 12, 13, 14, 15–21 are reachable via the
legacy wrapper. This is cleanup scope for Phase 4, not a gateway
concern — but worth knowing the contract is observed from two call
surfaces.

### 6. Anomalies and bugs

| ID | Where | Problem |
|---|---|---|
| FE-1 | `FeedbackButtons.tsx:52` | `fetch("/api/failure-reports", …)` is a same-origin relative URL. Hits `:3000/api/failure-reports`, which has no Next.js API route handler, so it 404s. Must be fixed to use `API_BASE_URL`. |
| FE-2 | `lib/api.ts:135-186` | `streamQuery()` has `isGateway` branching and targets `/sessions/{id}/query` when on gateway, `/sessions/{id}/query/stream` otherwise. Dead code after Phase 3 agent-stream migration (no caller remains). Delete in cleanup. |
| FE-3 | `lib/api.ts:12` vs `lib/env.ts:6-7` | Two independent default base URLs: `http://localhost:8000` (legacy) and `http://localhost:8000/api` (modern). Because the legacy wrapper expects no `/api`, callers that use it against the `/api`-mounted `app/` miss the mount. Confirm whether the legacy wrapper's callers work in prod; if yes, `NEXT_PUBLIC_API_BASE_URL` in `.env.local` overrides the default. |
| GW-1 | `gateway/routers/*.py` | Every dedicated backend call uses `/sessions/…` without `/api`. Blocks Option B; see Phase 1 decision. |

### 7. Not called by the UI today (but exist on backend)
Listed for completeness, since we want the gateway contract to be the
intended surface not the incidentally-exposed one. These can stay
internal or be promoted to the contract only when a UI use appears:
- `GET /documents/{id}/sections` (app)
- `GET /documents/{id}/chunks` (app)
- `GET /documents/{id}/pages` (app)
- `GET /documents/{id}/search` (app)
- `POST /documents/{id}/link-sections` (app)
- `GET /documents/{id}/integrity` (app)
- `GET /documents/{id}/hierarchy` (app)
- `GET /documents/{id}/context` (app)

Recommendation: keep these out of the gateway until a caller appears.
Internal endpoints leak surface area.

## Dispositions summary

Out of 25 live contract rows:

| Disposition | Count | Rows |
|---|---|---|
| forward (proxy catch-all) | 16 | 1, 2, 3, 4, 6, 7, 8, 11, 12, 15–21, 22, 23, 24 |
| enrich (dedicated) | 1 | 5 |
| sse-forward (dedicated or proxy) | 3 | 10, 13, 14 |
| static-forward | 1 | 25 |
| legacy — delete | 1 | 11 |
| reshape (optional) | 1 | 9 |
| bug to fix before/during refactor | 3 | FE-1, FE-2, FE-3 |

Takeaway: a correctly-wired `proxy.py` handles 16 of 25 rows for free.
Dedicated routes are justified only for row 5 (sessions fan-out) and
the three SSE rows (where we want the test coverage guarantee). Row 9
is an optional shape-adapter if we want to keep serving legacy
history rows through the new `/queries` shape — otherwise drop.

## Open question (Phase 1 blocker)

**Pick one, committing the whole refactor to that decision:**

- **Option A** — `app/` drops the `/api` prefix internally; gateway is
  the only service that knows about `/api`. Cleanest. Breaks any
  direct-hit dev URL people have bookmarked.
- **Option B** — `app/` keeps `/api`; gateway prepends it when
  forwarding. More strings-and-tape. Doesn't require any `app/` change.

Recommendation: **A**. The app/ is becoming an internal service —
internal callers (only the gateway) shouldn't need to know about a
public-contract prefix.

Awaiting decision before starting Phase 1.

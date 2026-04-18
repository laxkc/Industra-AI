# Web Frontend Refactor Plan v3

**Audience:** engineers working in `web/`.
**Starting point:** the v2 plan in `docs/web-refactor-plan.md` has landed. The frontend speaks the Phase-5 orchestrator, renders typed artifacts, has the trust-UX components, and is responsive. What remains are the *seams* v2 left in place intentionally — legacy duality, inline HTTP calls, unvalidated REST payloads, scattered auth plumbing — plus a handful of new constraints that the current `docs/api.md` now pins down but the code has not yet caught up to.

This plan is a sequenced cleanup, not a redesign. Ship each phase independently; each has numeric exit criteria and a one-commit rollback.

---

## 0. Goal in one sentence

Every byte crossing the browser boundary should pass through exactly one code path per concern — one HTTP client, one SSE parser, one auth injection point, one runtime-validated type — and every line that doesn't earn its keep under that rule gets deleted.

---

## 1. Gap inventory (observed in `web/` as of 2026-04-18)

The gaps are grouped by *where* they live and *why* they matter. File paths are explicit so the phase sections can reference them by shorthand.

### 1.1 Legacy duality v2 left in place

| Gap | Where | Why it matters |
|---|---|---|
| `ConversationEntry[]` (legacy) **and** `Record<string, ConversationEntryV2>` (reducer) coexist in the store | `web/store/conversation.ts` | Every action writes to both; reducers, tests, and hydration replay two shapes for one concept. Listed as "vestigial" in the file itself. |
| `ConversationEntry.artifacts: unknown[]` survives as an iteration hook for React keying | `web/store/conversation.ts` L26–31, L171–182 | Carries no data, but every consumer still reads it before falling through to `entriesV2[id].artifact`. |
| `hooks/use-query-stream.ts` is a 23-line shim | `web/hooks/use-query-stream.ts` | v2 §5 said delete it once `use-agent-stream` was the only path; it's still imported somewhere or kept "just in case". |
| `hydrateFromHistory` + `history-hydrate.ts::parseMaybeJson` fork on legacy string-content artifacts | `web/store/history-hydrate.ts` | Still needed for pre-Phase-4 rows. Once the backend reports zero string-content rows in Postgres, this branch is dead weight. |

### 1.2 HTTP transport scattered

| Gap | Where |
|---|---|
| `use-pipeline-stream.ts` hand-rolls `fetch` + `X-API-Key` + URL construction from `API_BASE_URL`, duplicating what `apiClient` already does | `web/hooks/use-pipeline-stream.ts` L37–47 |
| `use-agent-stream.ts` hand-rolls an SSE frame parser (split on `\n\n`, find `data:` line, trim, JSON.parse) | `web/hooks/use-agent-stream.ts` L234–240 |
| `use-pipeline-stream.ts` hand-rolls *a different* SSE parser (splits on `\n\n`, tracks both `event:` and `data:` lines) | `web/hooks/use-pipeline-stream.ts` L61–80 |
| `DocumentChips` retry button calls `fetch` directly for `POST /documents/:id/reset` | `web/components/conversation/DocumentChips.tsx` (per §17 of `api.md`) |
| `FeedbackButtons` posts `POST /failure-reports` via an inline `apiClient.post` | `web/components/conversation/FeedbackButtons.tsx` (per §17) |
| `lib/api/` only contains `sessions.ts` and `assets.ts` — no `documents.ts`, `jobs.ts`, `failure-reports.ts` | `web/lib/api/` |

### 1.3 Validation gaps

| Gap | Where |
|---|---|
| SSE events are zod-validated (`lib/events.ts`), but REST responses are cast to TypeScript types with no runtime check | All `lib/api/*` wrappers + SWR fetcher |
| `use-session.ts` uses `any` casts to re-shape `documents[]` (`original_filename` → `filename`, `created_at` coercion) | `web/hooks/use-session.ts` L17–29 |
| Invalid-UUID 500s from the backend leak to the UI as `backend_error` (acknowledged in `api.md` §13) | Axios error handler does not catch the malformed-ID case |

### 1.4 Naming convention: doc vs code

`api.md` §5 says *"snake_case on the wire, camelCase internally. Map at the axios boundary."* The code does the opposite: snake_case travels all the way into components (`session.session_id`, `doc.document_id`, `q.query_id`, `q.created_at`). **Pick one.** Either retrofit the boundary mapping (large but principled), or update the doc to match reality (fast but concedes the rule). Decision deferred to Phase C; both paths documented there.

### 1.5 Endpoints without callers, and callers without endpoints

| Endpoint | Caller status |
|---|---|
| `GET /api/failure-reports` | none (per `api.md` §17) |
| `PATCH /api/failure-reports/:id` | none |
| `GET /api/sessions/latest` | "legacy id-recovery path; not actively used" |
| `GET /api/jobs/:id`, `GET /api/jobs/:id/stream` | none (pipeline orchestrator uses them internally) |

Either build the UI that justifies the endpoint, or delete the (unused) wrapper. Per-endpoint decision in Phase E.

### 1.6 Cookie / session-id plumbing duplicated

`prox_session_id` is defined in two places: `store/session.ts` and `proxy.ts`. The max-age and encoding rules are repeated. A single shared constant module would eliminate a whole class of "edit one, forget the other" bugs.

### 1.7 Pagination and list size

`api.md` §11 flags `GET /sessions/:id/queries` as returning all rows. A session with hundreds of turns will ship a large payload and render a long DOM tree. The frontend has no virtualization today (`ConversationThread.tsx` maps straight over entries). Decide: virtualize in client, or push the backend to add pagination — see Phase F.

### 1.8 Versioning prep

`api.md` §3 says `/api/v1/**` is planned. The current `env.ts` hard-codes the `…/api` suffix in the base URL. When v1 lands, every wrapper has to know whether it's on v0 or v1 simultaneously during the transition window. See Phase G.

### 1.9 Design-system drift

v2 §21 introduced `lib/tokens.ts`. Since then Phase-5 components landed; spot-check shows some `p-3`/`p-4`/`text-sm`/`text-xs` arbitrary picks have crept back in. Not urgent, but worth a sweep — see Phase H.

---

## 2. Non-goals

Spelling these out so nobody sneaks them into a phase:

- **No UI redesign.** Component boundaries, layout, typography stay.
- **No state library swap.** Zustand + SWR is the target.
- **No ditching of axios.** We keep axios for REST and `fetch` for SSE. What changes is the *wrappers*, not the primitives.
- **No backend changes in this plan.** The backend owns its own cadence (`docs/agent-refactor-plan.md`). Anything that needs a backend change is flagged and routed to that plan, not done here.
- **No new routing patterns.** The edge proxy + cookie redirect from v2 stays as-is.

---

## 3. The phases at a glance

```
A. Finish v2 cleanup           (delete legacy dual entries, use-query-stream, vestigial types)
B. Unify HTTP transport        (one SSE parser, one auth injection, lib/api/* covers every endpoint)
C. Validate at the REST edge   (zod schemas mirror app/schemas; naming-convention decision lands)
D. Client-side resilience      (UUID guard, abort hygiene, redo-vs-retry split, stale-session)
E. Failure-reports decision    (either full triage view, or delete the unused endpoints from code)
F. Scale readiness             (history virtualization, session-list paging, page-image lazy-load)
G. API versioning prep         (base-URL path segments, dual-read shim for /api/v1 cutover)
H. DX + observability          (design-token sweep, SSE parse-error surfacing, test matrix)
```

Phases A–D are sequential (each unlocks the next). E is independent of A–D. F, G, H can run in parallel once A–D are done. Estimated size: A (S), B (M), C (M–L depending on naming decision), D (S), E (S or M), F (M), G (S), H (M).

---

## 4. Phase A — Finish v2 cleanup

**Goal:** one entry shape, one stream hook, one hydration path.

### 4.1 Scope

- Delete `ConversationEntry[]` and every action that writes to it; keep only `entriesV2: Record<string, ConversationEntryV2>`.
- Rename `entriesV2` → `entries` once the legacy is gone so consumers stop carrying the `V2` suffix forever.
- Delete `hooks/use-query-stream.ts` after confirming zero callers.
- Delete `ConversationEntry.artifacts: unknown[]` and every site that reads `entry.artifacts`.
- Collapse the legacy string-content hydration branch in `history-hydrate.ts::parseMaybeJson` once the backend confirms zero live rows with that shape *(coordination point — do not delete unilaterally)*.

### 4.2 Files touched

`web/store/conversation.ts`, `web/store/conversation-reducer.ts`, `web/store/history-hydrate.ts`, `web/store/__tests__/*`, `web/hooks/use-query-stream.ts` (deleted), `web/hooks/use-agent-stream.ts`, `web/components/conversation/ConversationThread.tsx`, `web/components/conversation/AnswerBlock.tsx`, `web/components/conversation/MessageGroup.tsx`, and any test fixtures in `web/__tests__`.

### 4.3 Acceptance criteria

- `rg -n "entriesV2\|use-query-stream\|entry.artifacts\b"` returns zero hits under `web/`.
- `ConversationEntry` TypeScript type deleted; `ConversationEntryV2` renamed to `ConversationEntry`.
- Unit tests for the conversation store shrink in LOC (one reducer, one action set).
- All Playwright scenarios in `web/e2e/` pass without code changes.
- Bundle size for the chat route drops measurably (track in PR body; v2's size budget check stays green).

### 4.4 Risks + rollback

Risk: a hidden consumer of `entries` (e.g., a ref used by an e2e test via data-testid naming) breaks silently. Mitigation: grep + TypeScript compilation is authoritative; `tsc --noEmit` must pass. Rollback: single revert — the phase is a deletion, not a refactor.

---

## 5. Phase B — Unify HTTP transport

**Goal:** one axios instance, one SSE parser, one auth-injection point, and a typed wrapper per endpoint that the components consume.

### 5.1 Scope

**5.1.1** Introduce `lib/sse.ts` — a tiny, generic SSE-stream reader. It takes a `Response` (from `fetch`) and an options bag: `{ framing: "data-only" | "event-and-data", onFrame(frame), onError(parseErr), signal }`. It owns the buffer, the `\n\n` split, the `: heartbeat` skip, the `TextDecoder({ stream: true })` dance, and the rolling-partial-frame guarantee. Both `use-agent-stream` and `use-pipeline-stream` consume it. The 12-event agent catalogue (§8.2 of `api.md`) lives on top; the pipeline's `event: <type>\ndata: <json>` shape lives on top; the parsers become 30 lines each.

**5.1.2** Centralize SSE auth. Today `use-pipeline-stream` rebuilds `X-API-Key` injection from env. Move this to a shared `lib/sse-fetch.ts` wrapper around `fetch` that: reads `API_KEY` from `env.ts`, sets `Accept: text/event-stream`, accepts `body`/`method`, returns the `Response`. Every SSE hook calls `sseFetch(url, opts)` — never raw `fetch`.

**5.1.3** Fill out `lib/api/*` so every endpoint in `api.md` §17 has a typed wrapper:

| New module | Endpoints covered |
|---|---|
| `lib/api/documents.ts` | `GET /documents/:id`, `GET /documents/:id/pages`, `POST /documents/:id/reset`, plus the five phase-trigger POSTs (even if only the Gateway calls them today — they belong in the wrapper for completeness and for eval scripts) |
| `lib/api/jobs.ts` | `GET /jobs/:id`, `GET /jobs/:id/stream` (calls `lib/sse.ts`) |
| `lib/api/failure-reports.ts` | `GET /failure-reports`, `POST /failure-reports`, `PATCH /failure-reports/:id` |
| `lib/api/health.ts` | `GET /health` (extracted from the inline hook call) |

Every wrapper takes typed input, returns a typed `Promise<T>`, and routes through `apiClient`. Components stop calling `apiClient.*` directly; hooks stop hand-rolling fetch for anything that isn't SSE.

**5.1.4** `DocumentChips` reset button and `FeedbackButtons` call sites switch to the wrappers.

### 5.2 Files touched

`web/lib/sse.ts` (new), `web/lib/sse-fetch.ts` (new), `web/lib/api/documents.ts` (new), `web/lib/api/jobs.ts` (new), `web/lib/api/failure-reports.ts` (new), `web/lib/api/health.ts` (new), `web/hooks/use-agent-stream.ts`, `web/hooks/use-pipeline-stream.ts`, `web/hooks/use-health.ts`, `web/components/conversation/DocumentChips.tsx`, `web/components/conversation/FeedbackButtons.tsx`.

### 5.3 Acceptance criteria

- Grep inside `web/` finds zero raw `fetch(` calls outside of `lib/sse-fetch.ts`.
- Grep finds zero raw `apiClient.` calls outside `lib/api/**` and the SWR fetcher.
- `lib/sse.ts` is unit-tested with: frames split across reads, empty data lines, `: heartbeat` comments, malformed JSON (must surface via `onError`, not throw), terminal events, abort mid-stream.
- Both SSE hooks drop ≥40% LOC from their current size (targets: `use-agent-stream.ts` from ~256 lines to ~150; `use-pipeline-stream.ts` from ~152 to ~100).
- No behavior change: all Playwright e2e scenarios pass; all SSE snapshot tests (to be added under `lib/__tests__/sse.test.ts`) pass.

### 5.4 Risks + rollback

Risk: subtle difference in how two SSE streams terminate (agent-stream aborts its own controller on `done`; pipeline-stream relies on the reader finishing). `lib/sse.ts` must preserve both without coupling them. Mitigation: keep the termination decision in the per-hook callback, not in `lib/sse.ts`. Rollback: wrappers are additive until the hook bodies switch over; revert the hook bodies only.

---

## 6. Phase C — Validate at the REST edge

**Goal:** a broken backend payload should surface in one known place (`GlobalErrorBanner` + thinking trail), not render garbage in the UI three components deep.

### 6.1 Scope

**6.1.1** Extend `lib/events.ts` into a full `lib/schemas/` directory that mirrors `app/schemas/` 1:1:

| Schema file (new) | Python source of truth | Used by |
|---|---|---|
| `lib/schemas/session.ts` | `app/schemas/session.py` | `lib/api/sessions.ts`, `hooks/use-session.ts`, `hooks/use-sessions.ts` |
| `lib/schemas/document.ts` | `app/schemas/document.py` | `lib/api/documents.ts` |
| `lib/schemas/query.ts` | `app/schemas/query.py` | `hooks/use-session-queries.ts`, `history-hydrate.ts` |
| `lib/schemas/job.ts` | `app/schemas/job.py` (inferred) | `lib/api/jobs.ts` |
| `lib/schemas/failure-report.ts` | `app/schemas/failure_report.py` | `lib/api/failure-reports.ts` |
| `lib/schemas/artifact.ts` (or keep in `events.ts`) | `app/schemas/query.py::Artifact` | `components/artifacts/ArtifactRouter.tsx` |
| `lib/schemas/error.ts` | `gateway/utils/errors.py` | Axios response interceptor |

Each wrapper in `lib/api/*` calls `.parse(response.data)` once and returns the parsed, typed value. Parse errors are converted to `AppError` with `code: "schema_mismatch"` and routed through `notifyGlobalError` *and* logged to the thinking trail if inside a turn.

**6.1.2** Collapse the `any`-cast re-shaping in `use-session.ts` into a single schema transform. Document mapping (e.g., `original_filename` → `filename` for the document store) becomes part of the schema layer, not a side effect in a `useEffect`.

**6.1.3** Decide the naming convention:

- **Option A — Retrofit to match the doc.** Every schema in `lib/schemas/` emits camelCase via zod's `.transform()`. `lib/types.ts` becomes camelCase. Every component already reading `session.session_id` flips to `session.sessionId`. Pros: matches `api.md` §5. Cons: broad diff, every test fixture moves, every inline literal key changes.
- **Option B — Update the doc.** Leave `web/` on snake_case (as today). Rewrite `api.md` §5 to say "snake_case on wire, snake_case internally — one convention for transparency." Pros: zero refactor. Cons: loses the ergonomic win of idiomatic TS.

Decision lives in a dedicated RFC appended to this plan before Phase C starts. Neither choice is done silently.

**6.1.4** Introduce a `lib/schemas/__registry__.ts` that lists every schema + every endpoint → schema pair, to make `api.md` §17 drift visible: the registry compiles only if every endpoint in §17 has a matching schema.

### 6.2 Files touched

`web/lib/schemas/*` (new folder), `web/lib/events.ts` (possibly split — agent events move or stay), `web/lib/api/*` (wrappers call `.parse`), `web/hooks/use-session.ts`, `web/hooks/use-session-queries.ts`, `web/lib/axios.ts` (enrich error normalization for `schema_mismatch`), `web/lib/types.ts` (regenerated if Option A, retained if Option B).

### 6.3 Acceptance criteria

- Every `lib/api/*` method validates its response before returning.
- MSW-based tests in `__tests__/msw` exercise a "bad payload" case for each wrapper and assert a `schema_mismatch` error surfaces.
- `lib/schemas/__registry__.ts` compiles only when every §17 endpoint has a schema.
- Under Option A: zero snake_case keys flow into props below `lib/api/*`. Under Option B: `api.md` §5 is updated in the same PR that closes Phase C.
- No user-visible behavior change on the happy path.

### 6.4 Risks + rollback

Risk: schema drift — if `app/schemas/*.py` changes, `lib/schemas/*` silently lags. Mitigation: add a CI check (already partially present via `docs/api-contract.md`) that diffs the two. Rollback: remove the `.parse()` call from a wrapper and fall back to `as T` casting; this restores pre-phase behavior per-endpoint.

---

## 7. Phase D — Client-side resilience

**Goal:** the UI handles the five known edge conditions without help from the user.

### 7.1 Scope

**7.1.1** UUID pre-check. `lib/api/sessions.ts::loadSessionFromStorage` (and every wrapper that takes an id from local state) validates the UUID shape before sending. A malformed id short-circuits to a clean "session not found" path instead of waiting for the 500 documented in `api.md` §13. Validator lives in `lib/ids.ts`.

**7.1.2** Stale-session detection. On mount of `app/sessions/[id]/page.tsx`, if `loadSessionFromStorage` returns `null` (404-on-known-id), clear the cookie *and* localStorage *and* redirect to `/sessions/new`. Today `loadSessionFromStorage` silently returns `null` and the UI shows empty state next to a stale sidebar.

**7.1.3** Abort hygiene. `use-agent-stream.ts` already owns an `AbortController`; `use-pipeline-stream.ts` does not — it relies on reader cancellation. Standardize: every SSE hook owns an `AbortController`, stored in a ref, aborted on unmount *and* on new-send. This also lets `useConversationStore.cancelActiveStream()` short-circuit a pipeline that's still running from a prior session switch.

**7.1.4** Redo vs retry. Today two loop mechanisms coexist:
- **Server redo** — the verifier sends `verdict.action = "redo"`; the reducer bumps `retryCount`, re-streams tokens.
- **Client retry** — user clicks a retry affordance; `use-agent-stream.retry()` re-POSTs with a fresh entry id (cap of 2).

These need a single vocabulary in the UI so the `retryCount` displayed to the user doesn't conflate them. Decision: `retryCount` = server redos only; client retries spawn a fresh entry id (as today) and are surfaced as a separate conversation turn with a "(retry)" label. `ThinkingTrail` needs to say which kind it is.

**7.1.5** `api.md` §18: *"query_stream turns are not idempotent — drop the partial and let the user retry."* Today a user-triggered cancel leaves the V2 entry in `streaming` status with no close-out event. The reducer needs a `cancelled` branch emitted locally by the cancel action so the entry renders a "cancelled by user" state, not a perpetual spinner.

**7.1.6** Cookie constant — unify `prox_session_id` and `COOKIE_MAX_AGE` into `lib/session-constants.ts`, imported by both `store/session.ts` and `proxy.ts`.

### 7.2 Files touched

`web/lib/ids.ts` (new), `web/lib/session-constants.ts` (new), `web/app/sessions/[id]/page.tsx`, `web/app/page.tsx`, `web/lib/api/sessions.ts`, `web/hooks/use-pipeline-stream.ts`, `web/hooks/use-agent-stream.ts`, `web/store/conversation-reducer.ts` (add `cancelled` branch), `web/components/conversation/ThinkingTrail.tsx`, `web/components/conversation/AnswerBlock.tsx`, `web/store/session.ts`, `web/proxy.ts`.

### 7.3 Acceptance criteria

- A unit test for `lib/ids.ts` covers UUID v4 acceptance + rejection of the 500-triggering malformed shapes.
- Manual smoke: typing `/sessions/xyz` in the URL bar redirects to `/sessions/new` with no console 500 error.
- A cancelled turn renders in the thread with a distinct status ("Cancelled") and no perpetual loader.
- `use-pipeline-stream` exposes `cancel()` that aborts mid-stream and cleans up job state in `useDocumentStore`.
- Server-redo count and client-retry count are displayed separately in the thinking trail.
- `rg -n "prox_session_id"` finds the string only in `lib/session-constants.ts`.

### 7.4 Risks + rollback

Risk: the `cancelled` reducer branch competes with an in-flight `done` from the server that arrives after the user cancels. Mitigation: reducer applies whichever arrives first and locks the entry; the abort controller ensures the server's later event is dropped on the wire anyway. Rollback: revert `cancelled` branch and restore the silent "`streaming` forever" behavior (regression, but restores pre-phase UX).

---

## 8. Phase E — Failure-reports decision

**Goal:** close the loop on the four unused endpoints.

### 8.1 Option E-1: Build the triage view (Medium)

- New route `app/admin/failure-reports/page.tsx` (plus `layout.tsx` for the admin shell) listing open reports (`GET /api/failure-reports`), clicking into a report renders the question + answer + user comment + suggested page, and offers two actions: "Mark triaged" and "Mark fixed" (both `PATCH /failure-reports/:id`).
- Gate behind an env flag (`NEXT_PUBLIC_ADMIN_ENABLED`) so prod doesn't expose it accidentally.
- `lib/api/failure-reports.ts` (from Phase B) is the only HTTP path.

### 8.2 Option E-2: Delete the unused endpoints (Small)

- Remove `GET /api/failure-reports` and `PATCH /api/failure-reports/:id` from `lib/api/failure-reports.ts`. Keep only `POST /failure-reports` (which `FeedbackButtons` needs).
- Also remove `GET /api/sessions/latest` from any legacy wrapper — `api.md` §17 already notes it's a legacy id-recovery path.
- Push a corresponding backend cleanup ticket to `docs/backend-cleanup-inventory.md` so the endpoints can be retired server-side too.

### 8.3 Decision rubric

If the PM / support team has articulated a use for failure-report triage within the next quarter → E-1. Otherwise → E-2. Either decision is explicit in the PR body that closes Phase E; silence is not an option (the wrappers exist in Phase B, so *something* must happen to them here).

### 8.4 Acceptance criteria (either path)

- Zero endpoint wrappers in `lib/api/*` that have no caller (except where `api.md` §17 explicitly marks them as gateway-triggered).
- If E-1: a Playwright scenario exercises the triage flow end-to-end against a seeded DB.

---

## 9. Phase F — Scale readiness

**Goal:** a session with 500 turns and a document with 300 pages should not ruin the UI.

### 9.1 Scope

**9.1.1** Virtualize `ConversationThread`. Introduce `@tanstack/react-virtual` (or similar) only if `entries.length > N` (proposed N = 40). Below the threshold, render plain map — keeps bundle + dev overhead low.

**9.1.2** Page-image lazy-load. `PageViewer` currently preloads every page png via `lib/page-images.ts`. Switch to IntersectionObserver-gated loading; only fetch pages within the visible range + a 2-page lookahead.

**9.1.3** Session-list paging. `GET /sessions?limit=N` supports `limit` but not cursoring. Frontend can still do "Show more" with a growing `limit` (doubling) until the backend adds cursor support — tracked against `api.md` §11 as a known gap that can be deferred.

**9.1.4** `GET /sessions/:id/queries` has no pagination — flag for backend (cross-plan coordination note, not implemented here). In the interim, soft-cap client rendering at 200 entries with a "Load older" chip that un-caps.

### 9.2 Files touched

`web/components/conversation/ConversationThread.tsx`, `web/components/sources/PageViewer.tsx`, `web/components/shell/SessionSidebar.tsx`, `web/hooks/use-sessions.ts`, `web/lib/page-images.ts`.

### 9.3 Acceptance criteria

- Synthetic test: seed a session with 500 turns; first-paint under 150 ms on a mid-range laptop; scrolling stays at 60 fps.
- Synthetic test: open a 300-page doc's viewer; initial fetch downloads ≤ 5 page pngs, not 300.
- Session sidebar "Show more" is keyboard-reachable and works with the existing SWR cache.

### 9.4 Risks

Risk: virtualization breaks the "smooth scroll to latest answer" behavior that streaming depends on. Mitigation: explicit `scrollToIndex` call when a new entry enters, tested in Playwright.

---

## 10. Phase G — API versioning prep

**Goal:** when `/api/v1/**` ships (backend Phase 5 per `api.md` §3), cutover is a single flag flip, not a mass edit.

### 10.1 Scope

**10.1.1** Split `env.ts`:

- `API_ORIGIN` = `http://localhost:8000` (no path).
- `API_PATH_PREFIX` = `/api` today, `/api/v1` tomorrow — reads from env with a default.

**10.1.2** Every wrapper composes `${API_ORIGIN}${API_PATH_PREFIX}/sessions/...`. The axios `baseURL` uses the composed value.

**10.1.3** Add a single-flag dual-read shim: if `API_PATH_PREFIX_FALLBACK` is set, a response with `404 not_found` on the primary prefix is retried against the fallback. Used only during the cutover week, then deleted.

**10.1.4** Document in `api.md` §3 the frontend side of the cutover — which env vars to flip and in what order.

### 10.2 Files touched

`web/lib/env.ts`, `web/lib/axios.ts`, every wrapper in `web/lib/api/*`, `web/next.config.ts` (images remotePatterns follow `API_ORIGIN`).

### 10.3 Acceptance criteria

- `rg -n "/api/"` inside `web/` finds zero hardcoded occurrences outside `lib/env.ts`.
- Flipping `API_PATH_PREFIX` in a `.env.local` changes the base URL globally with one app reload.
- The shim is behind an env flag and default-off.

---

## 11. Phase H — DX + observability

**Goal:** a new contributor finds the right file in ≤ 30 s; a parse error surfaces somewhere a user or oncall sees it.

### 11.1 Scope

**11.1.1** Design-token sweep. Re-audit every component for raw Tailwind literals (`p-3`, `text-sm`, etc.) that don't flow through `lib/tokens.ts`. Run an ESLint rule (custom) that flags off-token literals in `components/`.

**11.1.2** Thinking-trail parse-error visibility. Today parse errors go to `entry.parseErrors[]` but only render when the trail is expanded. Add a small pill count on the collapsed trail ("3 issues") when any parse error is present; colored neutral, not red, so it doesn't alarm users on recoverable drift.

**11.1.3** Endpoint → test coverage matrix. Build `docs/frontend-test-matrix.md` listing every endpoint in `api.md` §17 + the jest/MSW test that exercises it + the Playwright scenario that exercises it at the UI level. Empty cells are allowed but must be tracked.

**11.1.4** Contract fixtures. One canonical MSW handler per endpoint, in `__mocks__/handlers.ts`, seeded from the curl output in `api.md` §7. Tests compose from these rather than re-rolling fixtures inline.

**11.1.5** Lightweight frontend error log. Route every `AppError` with `status >= 500` or `code === "schema_mismatch"` to the browser console with a structured tag (`[prox:error]`) so oncall can grep session replay tooling for them.

### 11.2 Files touched

`web/eslint.config.mjs` (custom rule for tokens), `web/lib/tokens.ts` (audited + extended), `web/components/conversation/ThinkingTrail.tsx`, `docs/frontend-test-matrix.md` (new), `web/__mocks__/handlers.ts`, `web/lib/axios.ts`.

### 11.3 Acceptance criteria

- ESLint's token rule reports zero violations in `components/**`.
- `docs/frontend-test-matrix.md` has every `api.md` §17 endpoint with at least MSW coverage; Playwright coverage for the five user-facing flows (create session, upload, ingest, query, feedback).
- A thrown parse error in dev mode produces a pill on the thinking trail and a `[prox:error]` console log.

---

## 12. Cross-cutting concerns

### 12.1 Testing strategy per phase

| Phase | Unit | MSW (integration) | Playwright (e2e) |
|---|---|---|---|
| A | store + reducer | — | existing scenarios must pass |
| B | `lib/sse.ts`, each new `lib/api/*` module | SSE fake server + REST fake server | full SSE smoke remains green |
| C | each `lib/schemas/*` | bad-payload paths per endpoint | no new e2e required |
| D | `lib/ids.ts`, `cancelled` reducer branch | stale-session 404 flow | cancel-mid-stream Playwright |
| E | if E-1, triage view units | triage endpoint roundtrip | triage flow Playwright |
| F | virtualization threshold logic | — | 500-turn session perf snapshot |
| G | env composition | prefix-switch fixture | no new e2e |
| H | ESLint rule, parse-error pill | — | — |

### 12.2 Review rubric (for every phase PR)

- Does the PR link the phase + section in this doc?
- Does every acceptance criterion appear as a checkbox in the PR description, with the proof (test name, screenshot, or grep output)?
- Does the PR touch `api.md` §17 if it moves a caller?
- Does the PR add or update an entry in `docs/frontend-test-matrix.md` (from Phase H onward)?
- Does the PR preserve `tsc --noEmit` with zero errors and zero new `any`/`as` escapes?

### 12.3 Rollout + branching

- One branch per phase (`refactor/web-v3-a`, `-b`, …). Rebased weekly onto `main` to avoid long-lived divergence.
- Phases A–D land in order, each behind a feature flag only if it's user-visible (A/B are not, C/D are not behind flags because they are boundary-only). E is flagged if E-1. F's virtualization is automatic above threshold N and behind a flag that defaults on but can be flipped off mid-incident.
- G's shim is always behind a flag until cutover is confirmed.

### 12.4 Coordination points with other plans

- **`docs/agent-refactor-plan.md`** — Phase A's "delete legacy hydration" needs a backend confirmation that zero string-content artifact rows remain. Ticket that over before starting A.
- **`docs/backend-cleanup-inventory.md`** — Phase E-2's deletions should be mirrored server-side; open a ticket in that doc from this plan's PR.
- **`docs/api.md`** — every phase that moves a caller updates §17 in the same commit per the existing PR-gate rule.
- **`docs/api-contract.md`** — Phase C's schema registry should be diff-tested against `api-contract.md` in CI; either add that check here or agree on who owns it.

---

## 13. Success criteria for v3 as a whole

- `web/` has **one** HTTP client, **one** SSE parser, **one** auth-injection point, **one** validated-type layer.
- Zero `any` in `web/lib` and `web/hooks`; zero `as` casts at wrapper boundaries.
- Every endpoint in `api.md` §17 either has a typed wrapper with a caller, or is deleted from both code and doc.
- Every SSE event parse error is visible to the user (pill) and to oncall (console tag).
- A brand-new contributor can point to the file they would edit for any of: "add a new endpoint", "add a new agent event type", "change the empty state", "add a new artifact variant" — in under 30 seconds.
- `api.md`'s §5 naming rule and `web/` are aligned (regardless of which direction).
- Bundle size for the chat route does not grow; virtualization pays for itself when the threshold is hit.

---

## 14. What this plan explicitly does not do

- Does not add new features. Every phase is cleanup or hardening.
- Does not rewrite the state model. Zustand + SWR stays.
- Does not change routing. Edge proxy + cookie stays.
- Does not change how artifacts render. `ArtifactRouter` stays.
- Does not introduce SSR for the chat view — it remains client-rendered inside the session layout.
- Does not touch auth. Single-user, `X-API-Key`, as-is.

---

*Proposed by: the scout pass against `web/` on 2026-04-18, cross-referenced with `docs/api.md` as of the same date. When you disagree with a phase's scope, amend the section inline and route a review to the web-team owner before starting the PR.*

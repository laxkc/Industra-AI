# Prox Web Frontend Testing Plan

**System under test:** `web/` — a Next.js 16 (App Router) frontend for Prox, written in TypeScript, built on React 19 + Zustand + SWR + zod. Streams from the gateway via SSE; REST via a typed `lib/api/*` layer on top of axios.

**Audience:** frontend + QA engineers maintaining `web/`. Backend tests are covered by `docs/backend-testing-plan.md`; this plan does not re-test the gateway or the app server except where a frontend contract crosses into them.

**Authority:** a PR that modifies anything in `web/app`, `web/components`, `web/hooks`, `web/store`, `web/lib`, `web/proxy.ts`, or `web/next.config.ts` must pass the categories marked **required** in §18.

---

## 1. Purpose

Validate correctness, resilience, accessibility, and performance of the web frontend. Every category below names the exact file(s) under test and the specific contract it protects. No assumption is made about what the backend does beyond the contract in `docs/api.md`; the tests stub the backend where possible (MSW for REST, `ReadableStream` fakes for SSE) so the frontend suite is fully offline and deterministic.

---

## 2. System under test — concrete inventory

### 2.1 App shell

| Module | Role |
|---|---|
| `app/layout.tsx` | Root layout — `SWRProvider`, `TooltipProvider`, `GlobalErrorBanner` |
| `app/page.tsx` | Legacy root — redirects to `/sessions/:id` or `/sessions/new` |
| `app/sessions/[id]/page.tsx` | Session page — mounts `ConversationView`, `SourceRail`, `PageViewer` |
| `app/sessions/[id]/error.tsx` | Error boundary for the session route |
| `app/sessions/new/page.tsx` | Pending-state route for not-yet-created sessions |
| `app/error.tsx` | Global error boundary |
| `app/not-found.tsx` | 404 boundary |
| `proxy.ts` | Edge proxy — `/` → `/sessions/:id` or `/sessions/new` based on `prox_session_id` cookie |

### 2.2 Stores (Zustand)

| Store | Value type | Key concerns |
|---|---|---|
| `store/session.ts` | `SessionData \| null` | `prox_session_id` cookie, localStorage persistence |
| `store/documents.ts` | `documents[], jobsByDocument, processingDocumentId, uploadLoading` | Computed: `readyDocuments`, `queryDocumentIds`, `canQuery` |
| `store/conversation.ts` | `messages: Record<id, Message>` + `messageOrder: string[]` | Reducer-driven; `applyEvent` + `applyEvents` (batch) + `cancelMessage` |
| `store/ui.ts` | `globalError`, `sidebarCollapsed`, mobile sheets, `pageViewerCitation`, `pendingFragment` | Registered with `lib/store-bridge.ts` for axios error handoff |

### 2.3 Core contracts (Phase B / C of `docs/web-refactor-plan-v4.md`)

- **Message contract** — `lib/contracts/message.ts`. `Message { id, role, question, status, parts[], metadata, events, parseErrors, createdAt, updatedAt }`. `parts[]` is a tagged union: `text | token_stream | artifact | citation_set | plan | evidence | tool_call | clarification | verdict | error`.
- **Agent state machine** — `lib/state-machine/agent-turn.ts`. 11 states: `idle, planning, retrieving, streaming, verifying, redoing, done, clarifying, blocked, errored, cancelled`. Explicit `TRANSITIONS` table; illegal arrows logged as `parseErrors`.
- **Event pipeline** — `lib/sse.ts` (framing) + `lib/sse-fetch.ts` (auth) + `lib/event-queue.ts` (batching + coalescing + backpressure). 50 ms tick, structural-event immediate flush.

### 2.4 API surface

- `lib/axios.ts` — shared axios instance with `X-API-Key` injection, error normalisation into `AppError`, global-error bridge.
- `lib/sse-fetch.ts` — single auth-injection path for SSE.
- `lib/api/health.ts`, `sessions.ts`, `documents.ts`, `jobs.ts`, `failure-reports.ts`, `assets.ts` — typed wrappers.
- `lib/schemas/` — zod schemas mirroring `app/schemas/*.py`; validation via `lib/schemas/parse.ts::validate`.
- `lib/ids.ts` — UUID guard (`isValidUuid`, `assertValidUuid`).
- `lib/session-constants.ts` — shared `COOKIE_NAME`, `COOKIE_MAX_AGE`, `STORAGE_KEY`.

### 2.5 Hooks

| Hook | Responsibility |
|---|---|
| `use-session` | SWR fetch of `/sessions/:id`; short-circuits on invalid UUID and `"new"` |
| `use-sessions` | SWR fetch of `/sessions?limit=N` |
| `use-session-queries` | SWR fetch of `/sessions/:id/queries` → hydrates conversation store |
| `use-ensure-session` | Creates a session on first upload / query if the URL is `/sessions/new` |
| `use-agent-stream` | SSE POST to `/sessions/:id/query_stream`; dispatches to event queue |
| `use-pipeline-stream` | SSE GET on `/sessions/:id/documents/:d/process-stream` |
| `use-health` | SWR poll of `/health` |

### 2.6 Components (selected)

- Conversation: `ConversationView`, `ConversationThread`, `MessageGroup`, `AnswerBlock` (status-machine host), `StatusDispatch`, `InputBar`, `DocumentChips`, `ThinkingChips`, `ThinkingTrail`, `ConfidenceBadge`, `ClarificationCard`, `BlockBanner`, `ErrorBlock`, `RedoIndicator`, `EmptyState`.
- Artifacts: `ArtifactRouter`, `CalculatorArtifact`, `ConfiguratorArtifact`, `CardArtifact`, `MermaidArtifact`, `ImageArtifact`.
- Sources: `SourceRail`, `SourcePanel`, `SourceCard`, `PageViewer`, `CitedMarkdown`.
- Shell: `SessionSidebar`, `HistoryView`, `MobileTopBar`, `Header`.
- UI: `GlobalErrorBanner`, plus the shadcn primitives under `components/ui/`.

### 2.7 Testing infrastructure already in place

- `jest.config.ts` — two jest projects (`unit` in node env, `integration` in jsdom).
- `jest.setup.ts`, `jest.setup.msw.ts`, `jest.polyfills.ts` — global setup.
- `__mocks__/` — jest manual mocks.
- `tests/msw/` — `handlers.ts` + `server.ts` (MSW server lifecycle).
- `tests/integration/` — cross-layer tests.
- `playwright.config.ts` + `e2e/` — Playwright e2e (15 existing spec files, `01-bootstrap` through `15-responsive`).
- `p4_smoke.mjs`–`p7_smoke.mjs` — refactor-phase structural-invariant scripts.

---

## 3. Testing categories — overview

| # | Category | Purpose | Required for merge |
|---|---|---|---|
| 1 | Unit — stores | Pure reducer + action logic | ✓ |
| 2 | Unit — contracts | Message builders + state-machine invariants | ✓ |
| 3 | Unit — lib | SSE, event queue, axios, schemas, ids, tokens, citations | ✓ |
| 4 | Unit — API wrappers | Each `lib/api/*` method's happy path + schema-mismatch path | ✓ |
| 5 | Integration — hooks | SWR hooks, streaming hooks | ✓ |
| 6 | Integration — components | Per-component render + interaction | ✓ |
| 7 | State-machine tests | Every legal transition + every illegal arrow | ✓ |
| 8 | Event-pipeline tests | Queue coalescing, batching, backpressure, ordering | ✓ |
| 9 | Session-isolation + routing | Proxy redirect, UUID guard, stale-session handling | ✓ |
| 10 | End-to-end (Playwright) | User flows across full app | ✓ |
| 11 | Render-loop + perf | No infinite render loops, render-budget per turn | ✓ |
| 12 | Accessibility | Keyboard nav, ARIA, contrast, reduced motion | ✓ |
| 13 | Responsive + visual regression | Desktop / tablet / mobile breakpoints | nightly |
| 14 | Error-path + resilience | Error boundaries, banner, cancelled turns | ✓ |
| 15 | Schema drift | CI gate for zod ↔ backend schema snapshots | ✓ |
| 16 | Observability | Parse errors surface; console error tag format | ✓ |
| 17 | Security | XSS in markdown, link sanitisation, no secret leak | ✓ |
| 18 | Smoke scripts | Phase-invariant greps (pN_smoke.mjs) | ✓ |

---

## 4. Unit testing — stores

### 4.1 Objective

Pure reducer + action correctness. No DOM, no network. Runs in jest's `unit` project (node env).

### 4.2 Coverage map

| Store | Test file | Required cases |
|---|---|---|
| `conversation-reducer` | `store/__tests__/conversation-reducer.test.ts` | Every `AgentEventType` → expected `parts[]` / metadata / status transition. Illegal-transition logging. `retryMessage` + `appendParseError` pure builders. Full happy-turn walk (`idle → planning → retrieving → streaming → done`). BLOCK path. REDO path. |
| `conversation` | `store/__tests__/conversation.test.ts` | `beginMessage`, `applyEvent`, `applyEvents` (batch), `recordParseError`, `retryMessage`, `removeMessage`, `cancelMessage`. `hydrateFromHistory` idempotence + stomp-protection. `clear` resets all slices. |
| `documents` | `store/__tests__/documents.test.ts` | `addDocument` idempotence; `updateDocumentStatus` per status enum; `setJob` + `removeJob`; `canQuery` / `readyDocuments` / `queryDocumentIds` computed correctness. |
| `session` | `store/__tests__/session.test.ts` | `setSession` / `clearSession`; `getStoredSessionId` + `storeSessionId` (cookie + localStorage, `"new"` sentinel rejection); `clearStoredSessionId` clears both. |
| `ui` | `store/__tests__/ui.test.ts` + `ui-store.test.ts` | `globalError` set/clear; sidebar flags; `pendingFragment` push/consume; `pageViewerCitation` open/close; mobile sheet flags. |
| `history-hydrate` | `store/__tests__/history-hydrate.test.ts` | `historyRowToMessage`: minimal row → `parts[plan, text, done-events]`; card artifact (typed + legacy JSON-stringified); flowchart passthrough; unknown artifact_type drops to null; row with no artifact emits no artifact part. |

### 4.3 Acceptance per store

- Every action exercised; every computed selector exercised.
- No test relies on timer mocks unless the reducer uses a timer (none today).
- Every `set()` call in the store has a corresponding test that asserts the slice changed as expected.

---

## 5. Unit testing — contracts

### 5.1 Objective

Guard the contract modules in `lib/contracts/` and `lib/state-machine/`. These are the spine of §7 and §8; their tests block any PR that widens the surface without a matching test.

### 5.2 Message-contract tests

File: `lib/__tests__/contracts/message.test.ts` (create if missing).

- `createMessage({ id, question })` sets `status: "idle"`, `parts: []`, `metadata.retryCount: 0`, `userRetries: 0`, `confidenceBand: "medium"`.
- `appendPart` is pure; returns a new Message; `parts.length` grows by 1; `updatedAt` changes.
- `replacePartByType` replaces existing same-type; appends when missing; drops on `undefined`.
- `getPartByType`, `getPartsByType`, `hasPartOfType` return the expected slices.
- Ergonomic getters: `answerText` prefers finalised `text` over in-flight `token_stream`; `citations`, `artifact`, `plan`, `evidence`, `tools`, `verdict`, `clarification`, `errorPart` each return the typed payload or null.
- `retryMessage(prev, newId)` sets `metadata.userRetries = prev.metadata.userRetries + 1`, resets `metadata.retryCount` to 0, preserves `createdAt`.
- `appendParseError` grows `parseErrors[]` without touching `parts` or `events`.

### 5.3 State-machine tests

File: `lib/__tests__/state-machine/agent-turn.test.ts` (create if missing).

- **Every arrow in `TRANSITIONS` is reachable.** Iterate the table; for each `(from, on, to)`, assert `nextState(from, on) === to`.
- **Every illegal arrow returns `null`.** Build the exhaustive grid of `(state, trigger)` not in the table; every cell must resolve to `null`.
- **Predicates.** `isTerminal`, `isWorking`, `isStreamingPhase`, `isBeforeFirstToken`, `isDone`, `isErrored`, `isBlocked`, `isCancelled`, `isClarifying` — one test per function asserting the complete set of states it returns `true` for.
- **Effect applier.** `applyEffect` for each of the five `Effect.kind` variants mutates the Message correctly without touching unrelated fields.
- **Sugar constructors** (`appendPartEffect`, `replacePartEffect`, `setMetadataEffect`, `parseErrorEffect`) produce the expected `Effect` shape.

---

## 6. Unit testing — lib

### 6.1 SSE reader

File: `lib/__tests__/sse.test.ts` (already present — 133 LOC).

Required cases (already covered):
- Both framings (`data-only`, `event-and-data`).
- Frames split across multiple reads.
- Comment / heartbeat skipping.
- Blocks with no `data:` line dropped.
- Leading-space strip per SSE spec.
- Multi-`data:` lines joined with `\n`.
- Trailing partial frame drained.
- Abort-before-first-read exits cleanly.

Add if missing: AbortController aborted mid-stream (assert cleanup); malformed UTF-8 bytes handled without crash.

### 6.2 Event queue

File: `lib/__tests__/event-queue.test.ts` (already present).

Required cases:
- N consecutive mergeable events coalesce to 1 batch entry.
- Structural event flushes immediately.
- Non-structural waits for the 50 ms tick.
- Depth cap drops non-structural; structural never drop.
- FIFO order across coalesce + append mixes.
- `drain()` flushes synchronously.
- `dispose()` makes subsequent `enqueue` a no-op.

### 6.3 Axios

File: `lib/__tests__/axios.test.ts` (already present).

- `X-API-Key` interceptor attaches header when configured.
- FormData request strips preset `Content-Type` so the multipart boundary is set automatically.
- 4xx/5xx → normalised `AppError` with code + message + status.
- 401 and 503 trigger `notifyGlobalError` via the bridge.

### 6.4 Zod schemas + validate helper

File: `lib/__tests__/schemas/parse.test.ts` + per-schema `lib/__tests__/schemas/*.test.ts`.

- `validate(schema, data)` returns parsed value on success.
- On failure: throws `AppError { code: "schema_mismatch" }`, pushes to `notifyGlobalError`, message identifies the path + reason.
- Each schema in `lib/schemas/{session, document, query, job, failure-report, health, error, artifact}.ts` parses a canonical payload and rejects malformed payloads.

### 6.5 `lib/ids.ts`

File: `lib/__tests__/ids.test.ts` (already present).

- `isValidUuid` accepts RFC-4122 v1–v5, rejects malformed / empty / null.
- `assertValidUuid` throws `AppError { code: "not_found", status: 404 }` for bad ids.
- Specifically rejects the `api.md` §13-documented bad shapes (`"does-not-exist"`, `"garbage"`, `"xyz"`).

### 6.6 Other lib modules

| Module | Test file | Coverage |
|---|---|---|
| `lib/citations.ts` | `lib/__tests__/citations.test.ts` | `parseCitationMarkers`, `citedIndices`, `citationDomId`, `scrollToCitation` |
| `lib/env.ts` | `lib/__tests__/env.test.ts` | Default values; override via `NEXT_PUBLIC_*` env |
| `lib/events.ts` | `lib/__tests__/events.test.ts` | Zod parse of each of the 12 agent event types; malformed payload → error result |
| `lib/page-images.ts` | `lib/__tests__/page-images.test.ts` | URL building; null / undefined guards |
| `lib/prompts.ts` | `lib/__tests__/prompts.test.ts` | Prompt-template helpers |
| `lib/tokens.ts` | `lib/__tests__/tokens.test.ts` | Design-token shape + exports |
| `lib/swr-config.tsx` | `lib/__tests__/swr-config.test.tsx` | `fetcher` calls `apiClient.get` and returns `.data` |

---

## 7. Unit testing — API wrappers

### 7.1 Objective

Per `lib/api/*` module, validate the wrapper's contract: URL built correctly, method correct, body serialised correctly, response validated.

### 7.2 Tests

File: `lib/api/__tests__/sessions.test.ts` (present), `lib/api/__tests__/assets.test.ts` (present). Add:

- `lib/api/__tests__/documents.test.ts` — `get`, `pages`, `process`, `structure`, `reconstruct`, `chunk`, `embed`, `reset`. Each: happy path + UUID guard rejection + schema-mismatch rejection.
- `lib/api/__tests__/jobs.test.ts` — `get` (snapshot) + `stream` (SSE iterator).
- `lib/api/__tests__/failure-reports.test.ts` — `list`, `create`, `update`. `create` validates body + response.
- `lib/api/__tests__/health.test.ts` — `check()` round-trip.

### 7.3 Required assertions per wrapper

- URL matches `api.md` §7 (exact path).
- HTTP method matches.
- Body shape matches the request schema.
- On 2xx + valid body → returns typed value.
- On 2xx + malformed body → throws `AppError { code: "schema_mismatch" }`.
- On 4xx → propagates the gateway error envelope.
- UUID-guarded wrappers throw `AppError { code: "not_found" }` on malformed id **before** the network call.

---

## 8. Integration testing — hooks

### 8.1 Objective

Hook + store + SWR + MSW wired together in jsdom. Runs in jest's `integration` project.

### 8.2 Per-hook coverage

| Hook | Test file | Cases |
|---|---|---|
| `use-session` | `hooks/__tests__/use-session.test.tsx` (present) | Short-circuit on `"new"` and invalid UUID; SWR fetch on valid UUID; `data.documents` sync into document store on arrival; 404 sets `isError`. |
| `use-sessions` | `hooks/__tests__/use-sessions.test.tsx` (present) | `limit` param; empty list; error surfacing. |
| `use-session-queries` | `hooks/__tests__/use-session-queries.test.tsx` (present) | Hydration fires once per session id; subsequent re-renders don't re-hydrate. |
| `use-health` | `hooks/__tests__/use-health.test.tsx` (present) | `healthy` derives from `data.status === "ok"`; 60s refresh interval configured. |
| `use-pipeline-stream` | `hooks/__tests__/use-pipeline-stream.test.tsx` (present) | Connection opens; phase events update store; `pipeline_done` promotes to `embedded` + removes job; `pipeline_error` surfaces `globalError`; abort cancels cleanly. |
| `use-agent-stream` | `hooks/__tests__/use-agent-stream.test.tsx` (**add**) | Queue coalesces tokens; structural events flush immediately; `done` drains + aborts; `error` synthesises an error event; `retry()` caps on `userRetries`; `cancel()` transitions to `cancelled`. |
| `use-ensure-session` | `hooks/__tests__/use-ensure-session.test.tsx` (**add**) | Module-level promise dedup; creates session once on `/sessions/new`; returns existing id on real session route; passes hint (filename / query) for display-name naming. |

### 8.3 MSW handlers

`tests/msw/handlers.ts` + `tests/msw/server.ts`. Handlers required for every endpoint referenced in the hooks above — maintained alongside the schemas in `lib/schemas/` so a schema change triggers both sides.

---

## 9. Integration testing — components

### 9.1 Objective

Render + interaction for each non-trivial component. Props sourced from the actual `Message` + `DocumentData` shapes (no ad-hoc test-only types).

### 9.2 Required tests (status)

| Component | File | Present | Coverage |
|---|---|---|---|
| `StatusDispatch` | `components/conversation/__tests__/StatusDispatch.test.tsx` | ✓ | All 11 states × expected rendered leaf; cancelled banner; retry-cap on errored |
| `ThinkingChips` | `components/conversation/__tests__/ThinkingChips.test.tsx` | ✓ | Status chip per state; tool / evidence / verdict chips |
| `EmptyState` | `components/conversation/__tests__/EmptyState.test.tsx` | ✓ | Copy + suggested prompts |
| `ErrorBlock` | `components/conversation/__tests__/ErrorBlock.test.tsx` | ✓ | Retry exhaustion; retryable flag; partial answer surface |
| `ConversationThread` | `components/chat/__tests__/MessageList.test.tsx` | ✓ | `messageOrder.map` rendering; skeleton; empty state; scroll-follow |
| `ArtifactRouter` | `components/artifacts/__tests__/ArtifactRouter.test.tsx` | ✓ | Dispatch per artifact_type; unknown type drops to text fallback |
| `SourceRail` | `components/sources/__tests__/SourceRail.test.tsx` | ✓ | Pinned to latest done; falls back to earlier done on empty citations |
| `PageViewer` | `components/sources/__tests__/PageViewer.test.tsx` | ✓ | Opens on `pageViewerCitation`; closes on `closePageViewer`; bbox + page-image render |
| `SessionSidebar` | `components/shell/__tests__/SessionSidebar.test.tsx` | ✓ | Session list + active state; delete flow; new-task button |
| `HistoryView` | `components/shell/__tests__/HistoryView.test.tsx` | ✓ | Paging; active-session highlight |
| `MobileTopBar` | `components/shell/__tests__/MobileTopBar.test.tsx` | ✓ | Hamburger + sheet trigger |
| `GlobalErrorBanner` | `components/ui/__tests__/GlobalErrorBanner.test.tsx` | ✓ | Renders nothing when null; renders message + auto-dismiss timer |
| `InputBar` | `components/conversation/__tests__/InputBar.test.tsx` | **add** | Upload + query dispatch; MIME + size validation; disabled-state derivation; clarification-fragment append |
| `DocumentChips` | `components/conversation/__tests__/DocumentChips.test.tsx` | **add** | Status icon per doc status; re-index button gating; progress display |
| `CitedMarkdown` | `components/conversation/__tests__/CitedMarkdown.test.tsx` | **add** | `[N]` marker rendering → click opens PageViewer via UI store |
| `ConfidenceBadge` | `components/conversation/__tests__/ConfidenceBadge.test.tsx` | **add** | Colour per band; reason tooltip |
| `FeedbackButtons` | `components/conversation/__tests__/FeedbackButtons.test.tsx` | **add** | Thumbs-down modal; reason-code selection; submit via `lib/api/failure-reports::create` |
| `ClarificationCard` | `components/artifacts/__tests__/ClarificationCard.test.tsx` | **add** | Chips surface; onChoose pushes fragment to `ui.pendingFragment` |
| Calculator / Configurator / Card artifacts | `components/artifacts/__tests__/*.test.tsx` | **add** | Per-variant schema-conformant props render correctly; invalid payloads fall to text |

---

## 10. State-machine tests

### 10.1 Objective

Enforce that the state machine in `lib/state-machine/agent-turn.ts` cannot silently drift out of line with the `TRANSITIONS` table or the mermaid diagram in `docs/web-state-machine.mermaid`.

### 10.2 Tests

File: `lib/__tests__/state-machine/agent-turn.test.ts` (create if missing).

- **Transition exhaustiveness.** For every `(from, on)` pair, assert `nextState` returns the expected target or `null`. Table-driven; the test fixture is identical to `TRANSITIONS`, so a PR that adds a row must also add a test row.
- **No dead states.** Every `AgentState` is reachable from `idle` via some sequence of legal triggers.
- **Terminal states reject every trigger except `cancel`.** Assert `nextState(terminal, trigger) === null` for every terminal × trigger combination (except the universal `cancel` → `cancelled`, which is blocked from terminals).
- **Mermaid parity.** A companion smoke script (`scripts/check-state-machine-mermaid.mjs`) parses `docs/web-state-machine.mermaid` and asserts every arrow in the diagram has a row in `TRANSITIONS` and vice-versa.

### 10.3 Illegal-transition logging

- Feed the reducer a trigger that's illegal from the current state. Assert the message gains exactly one `parseErrors[]` entry with `error === "illegal_transition"` and `raw.from === currentState`, `raw.on === trigger`.
- Assert the status is unchanged.
- Assert the underlying event is still appended to `events[]` (for replay debugging).

---

## 11. Event-pipeline tests

### 11.1 Objective

Guard the SSE → parser → queue → reducer → store chain.

### 11.2 Tests

File: `lib/__tests__/event-queue.test.ts` (present) + `hooks/__tests__/use-agent-stream.test.tsx` (to add per §8.2).

- **Coalescing correctness.** 200 `token` events with incremental chunks collapse to ≤ 4 batches (50 ms tick × ~4 iterations).
- **Structural flush.** `plan → tool_start → token* → artifact → verdict → done` — each structural event produces an immediate batch boundary; assert the batch containing `plan` has no later events.
- **Backpressure.** Non-structural events past `depthCap: 500` drop; `onOverflow` callback fires with the dropped event; structural events at position >500 still flush.
- **Drain semantics.** Call `drain()` mid-stream — any buffered tokens flush synchronously before the call returns.
- **Dispose silences future enqueues.** After `dispose()`, subsequent `enqueue` calls are no-ops; timers are cleared.
- **Order invariant.** Across coalesce + append mixes: event order in the flushed batches equals input order.
- **Per-turn isolation.** Two concurrent `useAgentStream` hooks each own their own queue; no cross-contamination.

### 11.3 Performance budget

- 200-token stream produces ≤ 8 React commits on the streaming message subtree (measured via React Profiler in a synthetic render test). Target documented in `docs/web-refactor-plan-v4.md §3.4`.
- Non-streaming messages re-render 0 times during a stream (subscribe-by-id selector isolation).

---

## 12. Session-isolation + routing tests

### 12.1 Objective

Session cookie handling, edge-proxy redirects, UUID guards. Every loop class that has ever hit prod or pre-prod in the session layer is reproduced here as a regression test.

### 12.2 Tests

File: `__tests__/middleware.test.ts` (already present for `proxy.ts` — audit for completeness) + `app/sessions/[id]/__tests__/page.test.tsx` (add if missing).

- **Proxy redirect.** Cookie absent → `/` redirects to `/sessions/new`; valid cookie → `/sessions/:id`; malformed cookie (path traversal chars, CRLF, > 64 chars) rejected and falls through to `/sessions/new`.
- **UUID guard short-circuit.** `/sessions/garbage` — page-level `useEffect` calls `router.replace("/sessions/new")` exactly once; no second fire after the redirect (regression test for the earlier #185 loop).
- **`isError` + `"new"` sentinel.** Mounting `/sessions/new` never fires `router.replace` (the `isValidUuid(id)` guard filters). Simulate the `isError=true` scenario to confirm the stale-session effect still no-ops when `id === "new"`.
- **Stale-session redirect.** Real UUID that 404s → single `router.replace("/sessions/new")` + cookie + localStorage cleared.
- **Session store persistence.** `storeSessionId(id)` writes cookie + localStorage; `"new"` is rejected; `clearStoredSessionId` clears both.
- **Cookie roundtrip.** Write via `storeSessionId`, read via `getStoredSessionId`, resolve via `proxy.ts::resolveSessionRedirect`.

---

## 13. End-to-end testing (Playwright)

### 13.1 Objective

Exercise user flows through the full UI against a mocked backend (MSW at the browser level) or a local-compose backend (docker-compose, behind a `PLAYWRIGHT_E2E_LIVE=1` env flag).

### 13.2 Current spec coverage (`e2e/specs/`)

| Spec | Coverage |
|---|---|
| `01-bootstrap.spec.ts` | App boots; redirect chain; base layout |
| `02-session-picker.spec.ts` | Session picker / sidebar |
| `03-sidebar.spec.ts` | Sidebar navigation + collapse |
| `04-welcome-screen.spec.ts` | First-load empty state |
| `05-file-upload.spec.ts` | Drag-drop + button upload |
| `06-document-pipeline.spec.ts` | Pipeline stream → status transitions |
| `07-document-tray.spec.ts` | Document chips |
| `08-query-submit.spec.ts` | Submit query, receive response |
| `09-answer-workspace.spec.ts` | Answer + artifacts rendering |
| `10-message-list.spec.ts` | Thread rendering + scroll |
| `11-history-view.spec.ts` | History list + selection |
| `12-chat-input.spec.ts` | Input bar interactions |
| `13-error-handling.spec.ts` | Global error banner surfaces |
| `14-streaming.spec.ts` | SSE streaming behaviour |
| `15-responsive.spec.ts` | Mobile + tablet breakpoints |

### 13.3 Required additions

- **Cancellation end-to-end.** Start a query, click Stop, assert the `cancelled` banner appears and no perpetual spinner.
- **Clarification flow.** Query that triggers `needs_clarification` → chip renders → click → fragment appended to InputBar → submit resolves.
- **Retry end-to-end.** Trigger an error; click retry; new turn fires; after 2 retries the retry button shows "exhausted".
- **PageViewer open-close.** Click `[N]` marker in an answer; assert PageViewer opens with the correct page-image URL; close via Escape + outside click.
- **Source rail follows most-recent done.** Submit two queries; assert the rail switches to the latest citation set.
- **Failure-report submission.** Click thumbs-down; select reason; submit; assert network call to `/failure-reports` fires with the correct body.

### 13.4 Spec-level gates

- Every spec uses `test.describe.configure({ mode: "serial" })` if it mutates persisted state.
- Every spec cleans up in `afterAll` so `reuseExistingServer: true` doesn't leak state.
- No spec hardcodes a backend UUID; always retrieved from the API response.

---

## 14. Render-loop + performance tests

### 14.1 Objective

Prevent the specific class of bug that produced React error #185. These are regression tests for known loop patterns.

### 14.2 Tests

File: `components/conversation/__tests__/render-loop.test.tsx` (create).

- **Session page render bound.** Mount `/sessions/new` with MSW returning a fresh session; assert the page re-renders ≤ 5 times before settling.
- **UUID-guard no-loop.** Navigate to `/sessions/garbage`; assert `router.replace("/sessions/new")` fires exactly once; assert page render count ≤ 3.
- **Stale-session no-loop.** Mount a real UUID; MSW responds 404; assert the `isError` effect fires once; render count ≤ 4.
- **SourceRail stable identity.** Mount with `active = null`; re-render the parent 10×; assert `SourcePanel` receives referentially-equal `citations` and `citedIndices` arrays each time (uses module-level empty-array constants).
- **ConversationThread subscription isolation.** 50 messages in the store; flip one message's `parts`; assert only that message's `MessageGroup` commits (via `@testing-library/react` `act` + a render counter on each MessageGroup instance).

### 14.3 Perf budgets

- Bundle size for the chat route ≤ target (measured by `next build` + `@next/bundle-analyzer`, tracked in `docs/bundle-budget.json`).
- 200-token answer stream → ≤ 8 commits to the streaming message subtree (measured via a `Profiler` instrumentation test).
- First-paint on `/sessions/new` (cold SSR) ≤ 150 ms on a mid-range laptop (measured via Playwright's `trace` viewer in CI; advisory, not blocking).

---

## 15. Accessibility tests

### 15.1 Objective

The app is usable via keyboard, screen reader, and with reduced-motion / high-contrast OS settings.

### 15.2 Tests

- **Axe audit.** Run `@axe-core/playwright` against every page route in CI; fail on any "serious" or "critical" violation.
- **Keyboard navigation.** Tab order through `SessionSidebar` → `ConversationView` → `InputBar` → `SourceRail`. Every interactive element is tab-reachable in a logical order.
- **ARIA roles.** InputBar textarea has `aria-label`; attach button + send button; thumbs-up / thumbs-down have `aria-label`; dialogs (`Dialog`, `Sheet`) have `DialogTitle` + `DialogDescription`.
- **Focus management.** Opening PageViewer focuses its close button; closing returns focus to the marker that triggered it. Modal + sheet traps focus correctly.
- **Reduced motion.** CSS `prefers-reduced-motion` disables streaming-caret animation, loading spinners (or reduces to a static indicator).
- **Contrast.** Axe + manual check on `components/ui/` primitives against the Tailwind palette; all text hits WCAG AA.
- **Screen reader landmarks.** `<header>`, `<main>`, `<aside>`, `<nav>` landmarks present; live regions for streaming answer (`aria-live="polite"`) and global error banner (`aria-live="assertive"`).

---

## 16. Error-path + resilience tests

### 16.1 Objective

Graceful degradation under every error class documented in `api.md` §13 plus the local-only error classes (bundle load failure, chunk fetch failure, localStorage quota).

### 16.2 Tests

| Scenario | Expected behaviour |
|---|---|
| `POST /sessions` returns 400 | `createSession` rejects; `GlobalErrorBanner` surfaces message; upload flow aborts cleanly |
| `POST /sessions/:id/documents` returns 413 | File-too-large error; banner shows "≤ 50 MB" hint; upload button re-enabled |
| `POST /sessions/:id/documents` returns 415 | MIME-not-supported error; banner shows accepted types |
| `GET /sessions/:id` returns 503 | Global "backend unavailable" message; retry on next action |
| `GET /sessions/:id` returns 401 | Global "API key required" message |
| `POST /sessions/:id/query_stream` returns 400 | `errored` message rendered; retryable: true; retry button enabled |
| Schema mismatch on any endpoint | `GlobalErrorBanner` shows `schema_mismatch: <path>`; no crash |
| SSE socket closed mid-stream | Current turn flips to `errored` or drains to last event; subsequent turns work fine |
| Browser loses network mid-stream | Abort; retry surfaces; no console error spam |
| `localStorage` quota exceeded | `storeSessionId` fails silently; app still works from cookie |
| Bundle chunk fetch fails | Next.js error boundary catches; reload link appears |
| React error boundary catches | `app/error.tsx` or `app/sessions/[id]/error.tsx` renders Retry + Go home |

### 16.3 Regression guard

- The exact #185 loop chain documented in earlier investigation must have a dedicated test (§12 + §14) that fails if regressed.

---

## 17. Schema drift + security + observability

### 17.1 Schema drift (§F of the refactor plan)

- `lib/schemas/__registry__.ts::SCHEMA_REGISTRY` compiles only if every `api.md` §17 endpoint has a schema entry. CI gate: `tsc --noEmit`.
- `scripts/check-schema-drift.mjs` runs on every PR. Diffs zod-to-JSON-schema against the snapshots in `docs/schema-snapshots/`. A mismatch fails CI with a precise JSON-path diff.
- A backend-side snapshot-generator produces the snapshots; a backend PR that changes a schema without updating the snapshot fails the same gate.

### 17.2 Security

File: `tests/security/` (create).

- **Markdown XSS.** Feed `MarkdownContent` and `CitedMarkdown` a response containing `<script>`, `<iframe>`, `<img onerror>`, `javascript:` URLs — none survive sanitisation.
- **Citation marker injection.** `[N]` marker pointing past the citations array → no crash; falls to raw text.
- **No secret in globalError.** On 401 / 503, the error message shown does not contain header values or API key fragments.
- **Cookie scope.** `prox_session_id` cookie has `SameSite=Lax`, `path=/`, no `Domain` override.
- **External link safety.** Every external link rendered in markdown has `rel="noopener noreferrer"` + `target="_blank"`.
- **Content-Security-Policy compat.** No inline scripts; no `eval`; no `Function()` constructors. `strict-dynamic` CSP must work.

### 17.3 Observability

- **Parse-error pill.** Trigger a malformed SSE frame; assert `message.parseErrors[]` gains an entry; assert a "3 issues" pill appears on the collapsed thinking trail.
- **Console error tag.** Every `AppError` with `status >= 500` or `code === "schema_mismatch"` logs with `[prox:error]` prefix; test intercepts `console.log`/`console.error` and asserts the prefix.
- **Structured error data.** Every `[prox:error]` line is a JSON object with fields `code`, `message`, `status`, `source` (optional: `url`, `method`).

---

## 18. Execution strategy — required vs advisory

| Order | Category | Required per PR | Runs where |
|---|---|---|---|
| 1 | Unit — stores (§4) | ✓ | PR CI (`jest --selectProjects=unit`) |
| 2 | Unit — contracts (§5) | ✓ | PR CI |
| 3 | Unit — lib (§6) | ✓ | PR CI |
| 4 | Unit — API wrappers (§7) | ✓ | PR CI |
| 5 | Integration — hooks (§8) | ✓ | PR CI (`jest --selectProjects=integration`) |
| 6 | Integration — components (§9) | ✓ | PR CI |
| 7 | State-machine (§10) | ✓ | PR CI |
| 8 | Event-pipeline (§11) | ✓ | PR CI |
| 9 | Session-isolation + routing (§12) | ✓ | PR CI |
| 10 | End-to-end — Playwright headless Chromium (§13) | ✓ | PR CI |
| 10 | End-to-end — full matrix (Firefox + WebKit) | — | nightly |
| 11 | Render-loop + perf (§14) | ✓ | PR CI |
| 11 | Bundle budget | ✓ | PR CI |
| 12 | Accessibility (§15) | ✓ | PR CI (axe only); manual quarterly |
| 13 | Responsive / visual regression (§13.4) | — | nightly (Percy or similar) |
| 14 | Error-path (§16) | ✓ | PR CI |
| 15 | Schema drift (§17.1) | ✓ | PR CI |
| 16 | Security (§17.2) | ✓ | PR CI |
| 17 | Observability (§17.3) | ✓ | PR CI |
| 18 | Smoke scripts (§2.7) | ✓ | PR CI |

### 18.1 PR CI composition (≤ 10 min total)

```
jest --selectProjects unit               (~30 s)
jest --selectProjects integration        (~2 min — MSW + jsdom)
playwright test --project=chromium       (~5 min — 15 spec files + new additions)
tsc --noEmit                             (~40 s)
node scripts/check-schema-drift.mjs      (~10 s)
node p*_smoke.mjs                        (~5 s)
```

### 18.2 Nightly (≤ 45 min)

- Playwright Firefox + WebKit across all specs.
- Percy visual-regression across 6 key routes × 3 breakpoints.
- Axe full-page audit on every route.
- `next build` + bundle-analyzer diff vs last baseline.

---

## 19. Deliverables

| Artifact | Path | Status |
|---|---|---|
| Jest config (2 projects) | `web/jest.config.ts` | ✓ present |
| Jest setup files | `web/jest.setup.ts`, `jest.setup.msw.ts`, `jest.polyfills.ts` | ✓ present |
| MSW server + handlers | `web/tests/msw/` | ✓ present |
| Playwright config | `web/playwright.config.ts` | ✓ present |
| E2E specs (15 + additions) | `web/e2e/specs/` | partial |
| Schema drift script | `web/scripts/check-schema-drift.mjs` | ✓ present |
| Mermaid parity script | `web/scripts/check-state-machine-mermaid.mjs` | **add** |
| State-machine unit tests | `web/lib/__tests__/state-machine/` | **add** |
| Message-contract unit tests | `web/lib/__tests__/contracts/message.test.ts` | **add** |
| Render-loop regression tests | `web/components/conversation/__tests__/render-loop.test.tsx` | **add** |
| Per-API-wrapper tests | `web/lib/api/__tests__/*.test.ts` | partial — documents, jobs, failure-reports, health missing |
| Component tests for missing entries | §9.2 "add" rows | **add** |
| Security tests | `web/tests/security/` | **add** |
| Bundle budget manifest | `web/docs/bundle-budget.json` | **add** |
| CI workflow | `web/.github/workflows/test.yml` | **add** |
| Test coverage manifest | `web/docs/frontend-test-matrix.md` | **add** |

---

## 20. Maintenance rules

1. **PR-gate.** Any PR that adds a new `AgentEventType`, `AgentState`, message-part variant, artifact type, API wrapper, or route must add the matching test in the same commit. CI fails the PR otherwise.
2. **State-machine parity.** Any PR that changes `TRANSITIONS` in `lib/state-machine/agent-turn.ts` must update `docs/web-state-machine.mermaid` in the same commit. The mermaid-parity smoke script catches drift.
3. **Schema updates.** Any PR that changes `lib/schemas/*.ts` must update the corresponding snapshot under `docs/schema-snapshots/` (the drift script catches drift in both directions).
4. **Test matrix updates.** Any PR that adds an endpoint to `api.md` §17 must add a row to `web/docs/frontend-test-matrix.md` linking the wrapper, the hook, and at least one test at unit + integration + e2e level (empty cells allowed but tracked).
5. **Threshold updates.** Loosening a perf threshold (bundle budget, render-commit count) requires sign-off in the PR description.

---

## 21. Traceability — which category catches what kind of bug

| Bug class | Category |
|---|---|
| Render loop (React #185) | §12 + §14 |
| Stale SWR cache causing wrong render | §8 integration hooks |
| Illegal state transition accepted silently | §10 state-machine |
| Token flush creates too many commits | §11 + §14 perf budget |
| Artifact schema changed upstream | §17.1 drift gate |
| Markdown XSS | §17.2 security |
| Citation marker pointing past array | §17.2 + §9 CitedMarkdown |
| Focus trap broken in modal | §15 accessibility |
| Keyboard tab order broken | §15 |
| Bundle size blew out | §14 perf / §18 bundle diff |
| SSE heartbeat swallowed as a frame | §6 SSE reader |
| Queue coalesced a structural event | §11 event-pipeline |
| Cookie not cleared on stale-session redirect | §12 session-isolation |
| Upload 413 not surfaced | §16 error-path |
| Retry cap confused with server-redo count | §9 StatusDispatch / §10 state-machine |
| Two concurrent streams share a queue | §11 per-turn isolation |
| Proxy redirects `"new"` cookie value | §12 (`resolveSessionRedirect`) |

---

## 22. Out of scope (explicit)

- **Backend behaviour.** Verifier logic, tool execution, retrieval ranking, ingestion pipeline — covered by `docs/backend-testing-plan.md`.
- **Load-testing the browser.** Frontend performance is measured in commit counts + bundle size + paint time, not concurrent-user load. Backend load tests cover the server side.
- **Visual polish / pixel-perfect design review.** Handled out-of-band via design reviews + Percy nightly; not a CI gate.
- **Third-party dependency audit.** `npm audit` is a weekly chore, not a per-PR gate.
- **Mobile native apps.** Out of scope — this plan covers the web client only.

---

## 23. Conclusion

The bar: every route, every state, every event type, every API wrapper, and every component has a test with a file path, an input, an expected output, and a threshold. When §18's required categories are green and §19's deliverables all exist, the frontend is production-ready. When any required gate fails, the PR doesn't merge. The exact #185 render-loop class that caused the last incident is now a permanent regression test.

*Authored: 2026-04-18. Revise alongside any addition to `lib/schemas/`, `lib/state-machine/`, `lib/contracts/`, or a new route under `app/`.*

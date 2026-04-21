# Web Frontend Refactor Plan v4 — "Elite Production"

> **Supersedes** `docs/web-refactor-plan-v3.md`.
>
> v3 was a senior-level cleanup plan — good enough to stabilize the system. v4 keeps every v3 guarantee and adds the three things missing for staff-level, ChatGPT-class polish: an **explicit event pipeline**, an **enforced state machine**, and a **canonical message contract**. It also hardens the riskiest piece — Phase C (REST validation) — by treating schema drift as a CI failure instead of a human discipline.

---

## 0. Read this section first

### 0.1 The single sentence

One HTTP client, one SSE parser, one auth path, one validation layer, **one event queue, one state machine, one message contract**, and a token-batched render loop that never re-renders on every token.

### 0.2 Why v4 exists

v3 was judged "ready to build a stable AI agent frontend used by real users." The feedback was that *stable* and *elite* are different bars:

| Dimension | v3 status | v4 target |
|---|---|---|
| Duplicated HTTP / SSE paths | Removed in Phase B | Same (reordered as Phase E) |
| REST payload validation | Added in Phase C | Hardened with a CI drift gate |
| Event delivery to store | Reducer called per event | Queue with rAF/50 ms batching, token coalescing |
| Turn lifecycle | Status strings (`pending`, `streaming`, `done`) | Enforced state machine with illegal-transition logging |
| Message shape | Implicit (`ConversationEntryV2` shape) | Explicit `Message { id, parts[], status, metadata }` contract |
| Per-token re-renders | Every token re-renders the answer | Coalesced into 50 ms batches + memoised sub-trees |
| Naming convention | snake_case throughout web | Same (pending Phase F RFC) |

The four additions — message contract, state machine, event queue, render batching — are what separate a system that works from a system that *feels* built by a platform team.

### 0.3 What v4 is not

- Not a rewrite. Zustand + SWR + Next.js App Router stay.
- Not a redesign. No new components, no new layouts.
- Not a backend change. Every backend coordination point is marked; nothing is done unilaterally.
- Not a performance optimisation project. Perf is a consequence of the pipeline and batching, not a goal in itself.

---

## 1. The seven invariants

These hold across every phase. A PR that violates any of them does not merge.

1. **Transport invariant.** Exactly one `apiClient` (axios) for REST, exactly one `sseFetch` wrapper for streaming. Every REST call lives in `lib/api/**`. Every SSE call lives in `lib/api/**` or `hooks/use-*-stream.ts` on top of the shared SSE module. No raw `fetch` or inline `apiClient.*` in components.
2. **Parser invariant.** Exactly one SSE framing parser (`lib/sse.ts`). Both framings (`data:` only; `event:` + `data:`) are options to the same parser, not separate implementations.
3. **Auth invariant.** `X-API-Key` injected in exactly one place per transport (axios interceptor for REST; `sseFetch` for streams). Env is read once, from `lib/env.ts`.
4. **Validation invariant.** Every payload crossing the browser boundary — REST responses, SSE frames — is validated by a schema in `lib/schemas/**` before reaching a store or component. Mismatches route to one known sink (`notifyGlobalError` + thinking-trail `parseErrors`).
5. **Event-pipeline invariant.** `SSE frame → parser → queue → batched reducer → store` is the only path from wire to UI state for turn events. No hook writes turn state directly.
6. **State-machine invariant.** A turn's lifecycle is a typed state machine. Illegal transitions are logged, not silently absorbed. Every status displayed to the user derives from the machine's current state.
7. **Message-contract invariant.** A turn is a `Message` with `{ id, question, role, parts[], status, metadata, createdAt }`. `parts` is a typed discriminated union (`TextPart | TokenStreamPart | ArtifactPart | CitationPart | ClarificationPart | ErrorPart`). Renderers dispatch on the part's discriminator; the shape is single-source-of-truth in `lib/contracts/message.ts`.

Every phase closes one or more of these invariants. When all seven are closed, v4 is done.

---

## 2. Gap inventory (what invariants don't hold today)

Grouped by invariant so each phase can reference this table by row.

### 2.1 Transport (Invariant 1)

- `use-pipeline-stream.ts` hand-rolls `fetch` + `X-API-Key` + base URL composition.
- `DocumentChips` reset button calls `fetch` inline.
- `FeedbackButtons` calls `apiClient.post` inline.
- `lib/api/` covers only `sessions.ts` and `assets.ts`. No `documents.ts`, `jobs.ts`, `failure-reports.ts`, `health.ts`.

### 2.2 Parser (Invariant 2)

- `use-agent-stream` has its own frame parser (`data:`-only framing).
- `use-pipeline-stream` has a *different* frame parser (`event:` + `data:` framing). Same bugs, two codebases.

### 2.3 Auth (Invariant 3)

- REST `X-API-Key` lives in `lib/axios.ts` request interceptor.
- Stream `X-API-Key` lives inside `use-pipeline-stream.ts`'s header-building block. Duplication.

### 2.4 Validation (Invariant 4)

- SSE events validated by zod (`lib/events.ts`).
- REST responses cast to TS types with no runtime check. `use-session.ts` has literal `any` casts.
- No CI gate against backend-schema drift.

### 2.5 Event pipeline (Invariant 5)

- `use-agent-stream` calls `useConversationStore.getState().applyEventV2(id, ev)` *per event*, synchronously, inside the SSE read loop.
- Zustand fires subscribers per update. With a 500-token answer that's 500 store updates and (without memoisation) 500 React renders of the answer subtree.
- No queue, no batch, no backpressure, no coalescing.

### 2.6 State machine (Invariant 6)

- Turn status is four strings: `pending | streaming | done | error`. No `planning`, no `retrieving`, no `verifying`, no `redoing`, no `clarifying`, no `blocked`, no `cancelled`.
- Transitions are implicit — whatever the reducer writes is believed. Illegal transitions (e.g. `token` after `done`) are accepted silently.
- A cancelled turn stays `streaming` forever because there is no terminal event for user-cancel.

### 2.7 Message contract (Invariant 7)

- Two shapes coexist: legacy `ConversationEntry` (`id, question, answer, artifacts, status, createdAt`) and `ConversationEntryV2` (reducer shape). Neither is the contract; both are implementation details.
- "Parts" are implicit: answer text lives in one string, artifact in its own field, citations in another. No uniform iteration.
- Hydration of historical turns synthesises events to feed the reducer rather than producing a `Message` directly.

---

## 3. Core contracts (defined before any code moves)

Three contracts are ratified in `docs/web-contracts.md` before Phase B begins. They are not tentative; they are the target the phases execute against.

### 3.1 Message contract

A `Message` is the immutable record of one user turn. Shape in prose:

- `id` — UUID v4, generated client-side at send or received from the backend on hydration.
- `role` — `"user" | "agent"`. Today one pair per turn; the contract accepts arbitrary sequences for future multi-agent turns.
- `question` — the user's prompt (denormalised onto the agent message for convenience; the paired user message holds the canonical value).
- `parts[]` — ordered, typed discriminated union. Every wire event lands as either a new part or a mutation on the last part of a compatible type.
- `status` — derived from the state machine (§3.2). Never set directly.
- `metadata` — structured: `confidenceBand`, `pagesCited`, `citations`, `unresolved`, `hasArtifact`, `skillUsed`, `plan`, `verdict`, `latencyMs`, `retryCount` (server redos), `userRetries` (client retries).
- `createdAt`, `updatedAt` — ISO strings.
- `parseErrors[]` — non-empty only when invalid events were dropped on the way in.

`parts[]` discriminators:

- `text` — a finalised markdown block. Produced on backend `token` stream completion or from history hydration.
- `token_stream` — the in-flight accumulating string; coalesced from SSE `token` events. At most one per message, collapsed into `text` at stream end.
- `artifact` — the typed tagged-union artifact (`diagram | flowchart | calculator | configurator | card | text`).
- `citation_set` — the list of `Citation` objects and the `pages_cited`/`sections_cited` rollups.
- `plan` — the planner's output (intent, output type, skill, tool calls, clarification hint).
- `evidence` — retrieval results (chunks, pages, tool errors, truncation flag).
- `tool_call` — one `{ name, ok, error? }` record; appended on every `tool_start` / `tool_end` pair.
- `clarification` — terminal branching part; presence implies the state machine is in `clarifying`.
- `verdict` — the verifier's decision (`accept | redo | clarify | block`) with grounding + safety flags.
- `error` — terminal error part.

Every renderer in `components/conversation/**` switches on `part.type` and dispatches; no renderer reads the raw `ConversationEntry` anymore. History hydration *produces* a `Message` with `parts[]` populated directly — it stops synthesising events and stops going through the reducer at all (see Phase B).

### 3.2 Agent state machine

A turn has exactly one current state at a time. States:

```
idle → planning → retrieving → streaming → verifying → done
                                        ↘ redoing → planning (loop)
                                        ↘ blocked (terminal)
                                        ↘ clarifying (terminal)
                                        ↘ errored (terminal)
                                        ↘ cancelled (terminal)
```

Formal transitions (each labelled with the trigger event or action):

- `idle → planning`: on `send` (user action) or `plan` event, whichever arrives first.
- `planning → retrieving`: on `tool_start`.
- `retrieving → retrieving`: on `tool_start` / `tool_end` / `evidence`.
- `retrieving → streaming`: on first `token`.
- `planning → clarifying`: on `plan.needs_clarification === true` or a `clarification` event.
- `streaming → verifying`: on `artifact` (answer text complete, verifier about to run).
- `verifying → done`: on `verdict.action === "accept"` followed by `done`.
- `verifying → redoing`: on `verdict.action === "redo"` or `redo` event.
- `redoing → planning`: implicit (new plan follows the redo).
- `verifying → blocked`: on `verdict.action === "block"` or `block` event.
- `verifying → clarifying`: on `verdict.action === "clarify"`.
- `* → errored`: on `error` event or fetch-level failure (any non-terminal state).
- `* → cancelled`: on user `cancel()` action (any non-terminal state).

**Illegal-transition policy**: the reducer receives `(state, event)` and returns `(state', effect)`. If the transition is not in the table, the event is appended to `parseErrors[]` with `reason: "illegal_transition"`, the current state is preserved, and the event is dropped. No silent acceptance.

The machine is visualised in `docs/web-state-machine.mermaid` and rendered into the dev-only inspector (Phase K).

### 3.3 Event pipeline

Wire to UI, in strict order:

```
SSE bytes
  → lib/sse.ts (framing: split on \n\n, strip : comments, handle partial frames)
  → lib/events.ts (zod validate the JSON → typed AgentEvent | ParseError)
  → lib/event-queue.ts (buffer + coalesce + backpressure)
  → reducer (pure (state, event) → (state, effect))
  → store (one set() per flush)
  → React subscribers (memoised per-part selectors)
```

Queue rules:

- Flush cadence: every 50 ms, or on any event type in `{plan, artifact, clarification, verdict, redo, block, done, error}` — i.e. "structural" events flush immediately; `token` events are batched.
- Coalescing: consecutive `token` events for the same message collapse into one accumulated string delta before the reducer runs. A 200-token answer becomes ≤ 4 store writes, not 200.
- Backpressure: queue depth cap (proposed 500 events). If exceeded, non-structural events are dropped and a `parseError` with `reason: "queue_overflow"` is recorded. Structural events are never dropped.
- Flush on unmount: on `AbortController.abort()` the queue is drained one last time so the `cancelled` state is applied even if bytes are still buffered.
- Determinism: queue flushes in FIFO order. No reordering.

The queue lives at `lib/event-queue.ts`. The reducer is moved out of the store into `store/conversation-reducer.ts` (already there) and becomes **pure**: it never calls `set()`, it returns `{ nextState, sideEffects[] }`, and the queue's flush step is the only code that calls the store's action.

### 3.4 Performance budget (derived from the contracts)

- Per 50 ms tick: ≤ 1 store update, ≤ 1 React commit for the streaming message subtree.
- Per token: 0 React commits (batched into the 50 ms window).
- Per structural event (`artifact`, `verdict`, etc.): ≤ 1 React commit for the affected parts, zero for others.
- Frame time during streaming: 16 ms p95 on a mid-range laptop with a 500-token answer.

These numbers are tested in Phase I.

---

## 4. Phases — overview

```
A. Legacy cleanup              (S)  close invariant fallout before anything else moves
B. Message contract            (M)  the Message shape becomes the store's value type
C. Agent state machine         (M)  typed states + transitions + illegal-transition handling
D. Event pipeline + batching   (M)  queue, coalescing, backpressure, 50 ms flush
E. Transport unification       (M)  one HTTP client, one SSE parser, one auth path, lib/api/* coverage
F. REST validation + drift CI  (L)  zod schemas mirror app/schemas; CI fails on drift
G. Resilience                  (S)  UUID guard, abort hygiene, redo vs retry, cookie unification
H. Failure-reports decision    (S)  build triage view OR delete unused wrappers
I. Scale + perf budgets        (M)  virtualization, memoisation, measured budgets
J. Versioning prep             (S)  /api/v1 cutover readiness
K. DX + observability          (M)  event inspector, state-machine viz, drift CI, test matrix
```

Dependency graph: A → B → C → D → E → F → G; H, I, J, K land in parallel after G. C depends on B (machine operates on Messages). D depends on C (queue dispatches state transitions). F depends on B (schemas produce Message-compatible shapes). I depends on D (batching is the perf foundation). K depends on B, C, D, F (instrumentation visualises all four).

---

## 5. Phase A — Legacy cleanup

**Invariants closed (partial): 5, 7.** Deletes the dual-entry duality so Phases B–D can operate on one shape.

### 5.1 Scope

- Delete `ConversationEntry[]` in `store/conversation.ts`. Rename `entriesV2` → `messages`.
- Delete `ConversationEntry.artifacts: unknown[]`.
- Delete `hooks/use-query-stream.ts` after confirming zero callers via grep + `tsc --noEmit`.
- Collapse `history-hydrate.ts::parseMaybeJson`'s legacy string-content branch *after* a backend confirmation that zero live rows carry that shape. If confirmation is unavailable, leave the branch with a TODO and a deletion ticket routed to `docs/backend-cleanup-inventory.md`.

### 5.2 Files touched

`web/store/conversation.ts`, `web/store/conversation-reducer.ts`, `web/store/history-hydrate.ts`, `web/store/__tests__/*`, `web/hooks/use-query-stream.ts` (deleted), `web/hooks/use-agent-stream.ts`, `web/components/conversation/ConversationThread.tsx`, `web/components/conversation/AnswerBlock.tsx`, `web/components/conversation/MessageGroup.tsx`.

### 5.3 Acceptance criteria

- `rg -n "entriesV2|use-query-stream|entry\.artifacts\b"` under `web/` returns zero hits.
- `ConversationEntry` type deleted. `ConversationEntryV2` temporarily renamed `Message` (will be replaced by the real `Message` contract in Phase B).
- All existing Playwright scenarios pass unchanged.
- Bundle size for the chat route strictly decreases.

### 5.4 Risk + rollback

Risk: a hidden component depends on `entry.artifacts` as an iteration key. Mitigation: `tsc` is authoritative; no `any` escapes allowed in this PR. Rollback: single revert.

---

## 6. Phase B — Message contract

**Invariant closed: 7.**

### 6.1 Scope

**6.1.1** Create `lib/contracts/message.ts` with the `Message`, `MessagePart`, and every part discriminator from §3.1. Export pure constructors: `createMessage({ id, question, role })`, `appendPart(message, part)`, `replacePartByType(message, type, fn)`. No React, no store — just types and pure builders.

**6.1.2** Rewrite `store/conversation.ts` to store `messages: Record<string, Message>` plus `messageOrder: string[]` for iteration. Drop every legacy field. The store's actions become a small vocabulary: `beginMessage`, `applyTransition` (see Phase C), `finaliseMessage`, `cancelMessage`, `removeMessage`, `hydrateHistory`.

**6.1.3** Rewrite history hydration. `history-hydrate.ts::hydrateEntryFromHistory` currently synthesises AgentEvents to feed the reducer. Replace it with a direct `historyRowToMessage(row)` that *produces a Message* — no event synthesis, no reducer detour. The event pipeline exists only for live SSE; history is a materialised snapshot.

**6.1.4** Update every component that reads from the store to read `Message` and switch on `part.type`. `AnswerBlock` becomes a `parts.map()` with a per-type component (`<TokenStreamView>`, `<TextView>`, `<ArtifactView>`, `<CitationSetView>`, `<PlanView>`, etc.). Each part view is `React.memo`'d with a stable-reference comparator.

**6.1.5** Migration ergonomics. A throw-away adapter `legacyEntryToMessage(entry)` lives for the duration of Phase B so pre-existing test fixtures don't all have to move in one PR. Delete the adapter in Phase B's last commit.

### 6.2 Files touched

`web/lib/contracts/message.ts` (new), `web/lib/contracts/parts.ts` (new), `web/store/conversation.ts`, `web/store/history-hydrate.ts`, `web/components/conversation/*` (all renderers), `web/store/__tests__/*`, `web/__tests__/fixtures/*`.

### 6.3 Acceptance criteria

- `rg -n "ConversationEntryV2\|ConversationEntry\b"` under `web/` returns zero hits.
- `rg -n "entry\.answer\|entry\.artifacts"` returns zero hits.
- Every component under `components/conversation/**` reads `message.parts` and nothing else.
- `history-hydrate.ts` has no import of the reducer.
- Unit tests for `lib/contracts/message.ts` cover constructor, append, replace-by-type, equality.
- Playwright scenarios pass unchanged.

### 6.4 Risk + rollback

Risk: part ordering divergence between live streaming (append-as-events-arrive) and history (append-from-materialised-row). Mitigation: the row-to-message builder walks the same order the reducer would produce, tested with a golden-file suite. Rollback: keep the reducer-based hydration as a fallback import for one release before deletion.

---

## 7. Phase C — Agent state machine

**Invariant closed: 6.**

### 7.1 Scope

**7.1.1** Create `lib/state-machine/agent-turn.ts`. Exports a typed `AgentState` union, a `Transition` map, and a pure `reduceState(state, event): { nextState, effect }` function. `effect` is one of `none`, `append_part(type, payload)`, `replace_part(type, payload)`, `append_parse_error(reason, payload)`. No imports of React or the store.

**7.1.2** Rewire `store/conversation-reducer.ts` to compose `reduceState` + `applyEffect`:

- `reduceState` decides the next state and the effect from the event.
- `applyEffect` mutates the `Message` per the returned effect.
- Illegal transitions return `effect: append_parse_error('illegal_transition', event)` and keep the state.

**7.1.3** Visualise the machine in `docs/web-state-machine.mermaid` with every transition labelled by trigger event. Link from `components/conversation/ThinkingTrail.tsx` when expanded in dev mode.

**7.1.4** Surface state in the UI. `ThinkingChips` reads `message.status` (derived from state) and shows distinct copy for `planning | retrieving | streaming | verifying | redoing | clarifying`. `AnswerBlock` renders terminal-state banners for `blocked | cancelled | errored`.

**7.1.5** Delete the old string-status union (`"pending" | "streaming" | "done" | "error"`). `message.status` is the `AgentState`.

### 7.2 Files touched

`web/lib/state-machine/agent-turn.ts` (new), `web/store/conversation-reducer.ts`, `web/store/conversation.ts`, `web/components/conversation/ThinkingChips.tsx`, `web/components/conversation/ThinkingTrail.tsx`, `web/components/conversation/AnswerBlock.tsx`, `web/components/conversation/BlockBanner.tsx`, `web/components/conversation/ErrorBlock.tsx`, `docs/web-state-machine.mermaid` (new).

### 7.3 Acceptance criteria

- Unit tests walk every transition from the §3.2 table plus every illegal transition; all 40+ cases green.
- Illegal-transition attempts produce one `parseErrors[]` entry per occurrence.
- `grep -n "status === 'streaming'"` etc. returns zero hits outside the state-machine module and one translation helper.
- The mermaid diagram compiles (checked in CI).
- `ThinkingChips` shows distinct copy for each intermediate state (manual + snapshot test).

### 7.4 Risk + rollback

Risk: a server event sequence we didn't document exists in production logs; treating it as illegal breaks real turns. Mitigation: before merging, replay a week of production SSE logs through the machine offline and tune the transition table. Rollback: revert reducer to accept anything; keep the machine module for the next attempt.

---

## 8. Phase D — Event pipeline + batching

**Invariant closed: 5.** Also ties off the performance budget from §3.4.

### 8.1 Scope

**8.1.1** Create `lib/sse.ts`. Generic SSE reader: takes a `Response`, emits frames via async iterator. Options: `framing: "data-only" | "event-and-data"`, `signal`. Owns the `\n\n` split, the `: heartbeat` skip, the partial-frame rolling buffer, the `TextDecoder({stream:true})` handling.

**8.1.2** Create `lib/sse-fetch.ts`. Wraps `fetch` with `Accept: text/event-stream`, injects `X-API-Key` from `lib/env.ts`, returns the `Response`. Every SSE hook uses this — never raw `fetch`.

**8.1.3** Create `lib/event-queue.ts`. Per-turn queue: `enqueue(event)`, `flush()`, `drain()`, `onFlush(callback)`. Rules from §3.3:

- `token` events coalesce: consecutive tokens for the same turn merge into one `{ type: "token", delta: <concatenated> }`.
- Structural events (`plan | tool_start | tool_end | evidence | artifact | clarification | verdict | redo | block | done | error`) trigger immediate flush on enqueue.
- Time-based flush tick every 50 ms while queue is non-empty.
- Depth cap 500; over-cap non-structural events are dropped with a `queue_overflow` parse error.
- `drain()` flushes synchronously on abort / unmount.

**8.1.4** Rewire `use-agent-stream.ts`. It now only: opens the SSE connection via `sseFetch`, parses frames via `lib/sse.ts`, validates via `lib/events.ts`, enqueues onto the event queue. The queue's `onFlush` callback calls `useConversationStore.getState().applyTransitions(messageId, batch)`, which loops through `reduceState + applyEffect` once per event then calls `set()` **once** for the whole batch.

**8.1.5** Rewire `use-pipeline-stream.ts` similarly. Its events are not agent events, but the same queue machinery applies (batched `phase_progress` updates, immediate flush on `phase_start` / `phase_done` / `pipeline_done` / `pipeline_error`).

**8.1.6** Introduce a **per-message selector** for the streaming part to avoid re-rendering the whole thread on every flush. `useMessage(id)` subscribes to only that slice via Zustand's `subscribeWithSelector`. The thread uses `messageOrder` and a memoised key; per-message subscriptions live on the row.

### 8.2 Files touched

`web/lib/sse.ts` (new), `web/lib/sse-fetch.ts` (new), `web/lib/event-queue.ts` (new), `web/hooks/use-agent-stream.ts`, `web/hooks/use-pipeline-stream.ts`, `web/store/conversation.ts` (add `applyTransitions` batch action, add per-message subscription), `web/components/conversation/ConversationThread.tsx`, `web/components/conversation/MessageGroup.tsx`.

### 8.3 Acceptance criteria

- Unit tests for `lib/sse.ts`: partial frames, heartbeats, empty data lines, malformed JSON (routed to error, not thrown), abort mid-stream, both framings.
- Unit tests for `lib/event-queue.ts`: coalescing N tokens → 1 batch, immediate flush on structural events, depth cap, drain on abort, FIFO order.
- Benchmark: 500-token answer produces ≤ 15 store updates and ≤ 15 commits to the streaming message subtree (validated via `useSyncExternalStore` commit counter or Profiler).
- Both SSE hooks shrink: `use-agent-stream.ts` from ~256 LOC to ≤ 120; `use-pipeline-stream.ts` from ~152 to ≤ 100.
- `rg -n "\\bfetch\\(" web/` — hits only in `lib/sse-fetch.ts`.
- Playwright scenarios pass.

### 8.4 Risk + rollback

Risk: batching changes felt latency. A 50 ms flush is imperceptible for text but can feel janky for `artifact` reveal if it's batched — solved by structural events forcing immediate flush. Risk: backpressure drop hides real events. Mitigation: parseErrors surface drops to the thinking trail. Rollback: `lib/event-queue.ts`'s flush cadence is configurable; set to 0 ms (no batching) to behave like v3.

---

## 9. Phase E — Transport unification

**Invariants closed: 1, 2, 3.** (Parser and auth already unified in D; this phase cleans up REST.)

### 9.1 Scope

**9.1.1** Fill out `lib/api/`:

| Module (new) | Covers |
|---|---|
| `lib/api/documents.ts` | `GET /documents/:id`, `GET /documents/:id/pages`, `POST /documents/:id/reset`, and the five phase-trigger POSTs |
| `lib/api/jobs.ts` | `GET /jobs/:id`, `GET /jobs/:id/stream` (via `lib/sse.ts`) |
| `lib/api/failure-reports.ts` | `GET /failure-reports`, `POST /failure-reports`, `PATCH /failure-reports/:id` |
| `lib/api/health.ts` | `GET /health` |

Every wrapper: typed input → typed output, routes through `apiClient`, never reads `process.env` directly.

**9.1.2** Migrate call sites:

- `DocumentChips` retry button → `documents.reset(docId)`.
- `FeedbackButtons.postFailureReport` → `failureReports.create(...)`.
- `use-health` → `health.check()`.

**9.1.3** Delete the legacy `loadSessionFromStorage` — it predates the proxy-cookie redirect and is no longer the primary recovery path. Move its single remaining caller to a plain `sessions.get(id)` via the hook.

### 9.2 Files touched

`web/lib/api/documents.ts` (new), `web/lib/api/jobs.ts` (new), `web/lib/api/failure-reports.ts` (new), `web/lib/api/health.ts` (new), `web/components/conversation/DocumentChips.tsx`, `web/components/conversation/FeedbackButtons.tsx`, `web/hooks/use-health.ts`, `web/lib/api/sessions.ts` (trim), `web/hooks/use-session.ts`.

### 9.3 Acceptance criteria

- `rg -n "\\bapiClient\\." web/` hits only in `lib/api/**` and the SWR fetcher.
- `rg -n "fetch\\(" web/` hits only in `lib/sse-fetch.ts`.
- Every endpoint in `api.md` §17 maps to exactly one `lib/api/*` module function.
- Playwright scenarios pass.

### 9.4 Risk + rollback

Risk: a wrapper's signature doesn't match a component's existing call site; Phase E becomes a prop-drilling refactor. Mitigation: signatures match the Python wrappers in `app/schemas/*.py` exactly, which already match what components send. Rollback: each wrapper is added behind a per-endpoint feature flag during a transition week.

---

## 10. Phase F — REST validation + schema-drift CI

**Invariant closed: 4.**

### 10.1 Scope

**10.1.1** Create `lib/schemas/` with zod schemas mirroring each Python pydantic schema in `app/schemas/`:

| Schema file (new) | Mirrors | Consumed by |
|---|---|---|
| `lib/schemas/session.ts` | `app/schemas/session.py` | `lib/api/sessions.ts`, `hooks/use-session.ts`, `hooks/use-sessions.ts` |
| `lib/schemas/document.ts` | `app/schemas/document.py` | `lib/api/documents.ts` |
| `lib/schemas/query.ts` | `app/schemas/query.py` | `hooks/use-session-queries.ts`, `lib/contracts/message.ts` historyRowToMessage |
| `lib/schemas/job.ts` | `app/schemas/job.py` | `lib/api/jobs.ts` |
| `lib/schemas/failure-report.ts` | `app/schemas/failure_report.py` | `lib/api/failure-reports.ts` |
| `lib/schemas/artifact.ts` | `app/schemas/query.py::Artifact` | `components/artifacts/ArtifactRouter.tsx` |
| `lib/schemas/error.ts` | `gateway/utils/errors.py` | `lib/axios.ts` response interceptor |

Every `lib/api/*` wrapper calls `.parse(response.data)` before returning. Parse failures become `AppError { code: "schema_mismatch" }` and route to `notifyGlobalError` + thinking-trail `parseErrors[]`.

**10.1.2** Schema-drift CI gate. Add `scripts/check-schema-drift.ts` (run in CI):

- Parses `app/schemas/*.py` via a minimal Python AST dump into JSON (or uses an existing generator like `datamodel-code-generator`).
- Compares field sets, types, and enum values against `lib/schemas/*.ts` exports.
- Fails CI on any mismatch with a precise diff.

Alternative implementation (simpler): each Python schema ships a `.to_json_schema()` snapshot committed to `docs/schema-snapshots/*.json`. Web CI compares `lib/schemas/*.ts`'s JSON-schema output (via zod-to-json-schema) against the snapshot. A backend PR that changes a schema must update the snapshot, which the frontend CI then picks up.

**10.1.3** Schema registry. `lib/schemas/__registry__.ts` lists every endpoint + its schema pair; compiles only when every `api.md` §17 endpoint has a schema attached. This is the `Record<EndpointPath, Schema>` that `api-contract.md` drift gets diffed against.

**10.1.4** Naming-convention RFC. This phase cannot merge until the snake_case-vs-camelCase decision from v3 §6.1.3 is ratified. The RFC is a one-page doc in `docs/rfcs/frontend-naming.md`. Two outcomes:

- **Option A (retrofit).** zod schemas `.transform()` to camelCase at the validation boundary. `lib/types.ts` and everything downstream is camelCase. `api.md` §5 stays as-is.
- **Option B (update the doc).** schemas keep snake_case outputs. `api.md` §5 is rewritten to match reality. No refactor beyond Phase F's planned scope.

### 10.2 Files touched

`web/lib/schemas/**` (new), `web/lib/api/**` (every wrapper gains `.parse`), `web/lib/axios.ts` (adds `schema_mismatch` error code), `web/hooks/use-session.ts` (drops `any` casts), `scripts/check-schema-drift.ts` (new), `.github/workflows/*.yml`, `docs/schema-snapshots/*.json`, `docs/rfcs/frontend-naming.md`.

### 10.3 Acceptance criteria

- Every `lib/api/*` method validates its response before returning.
- `tsc --noEmit` in `web/` surfaces zero `any` in `lib/**` and `hooks/**`.
- MSW-based integration tests include a "malformed payload" case per wrapper; `schema_mismatch` is routed to the banner.
- Schema drift CI check runs on every PR; tests pass when the backend schema matches; tests fail when any field is added/removed/retyped without updating the snapshot + the web schema.
- The naming RFC is merged before the first Phase F code PR.

### 10.4 Risk + rollback

Risk: a schema mirror drifts silently between backend PR merge and the web snapshot update. Mitigation: the drift gate runs on *both* backend and web PRs, so backend PRs that change a schema without updating the snapshot also fail. Rollback: disable `.parse()` calls one wrapper at a time via a per-endpoint flag; CI continues to warn.

---

## 11. Phase G — Resilience

**Invariants supported: 5, 6 (via `cancelled` state).**

### 11.1 Scope

**11.1.1** UUID pre-check (`lib/ids.ts`). Every wrapper that takes an id short-circuits invalid UUIDs to a clean `AppError { code: "not_found" }` instead of waiting for the 500 documented in `api.md` §13.

**11.1.2** Stale-session detection. `app/sessions/[id]/page.tsx` checks session existence on mount; on 404, clears cookie + localStorage and redirects to `/sessions/new`.

**11.1.3** Cancellation wiring. Every SSE hook owns an `AbortController` in a ref, aborted on unmount and on new-send. `cancelActiveStream()` on the store triggers the abort; the state machine transitions to `cancelled`; the event queue drains one last time so the terminal state renders.

**11.1.4** Redo vs retry semantics. `metadata.retryCount` increments only on server redos (`verdict.action === "redo"`). Client retries spawn a fresh `Message` with a new id and `metadata.userRetries` = N on the new message. `ThinkingTrail` labels them distinctly.

**11.1.5** Cookie constant. `lib/session-constants.ts` holds `COOKIE_NAME`, `COOKIE_MAX_AGE`, `STORAGE_KEY`. Imported by `store/session.ts` and `proxy.ts`.

### 11.2 Files touched

`web/lib/ids.ts` (new), `web/lib/session-constants.ts` (new), `web/app/sessions/[id]/page.tsx`, `web/app/page.tsx`, `web/lib/api/sessions.ts`, `web/hooks/use-agent-stream.ts`, `web/hooks/use-pipeline-stream.ts`, `web/store/conversation.ts`, `web/store/session.ts`, `web/proxy.ts`.

### 11.3 Acceptance criteria

- Unit tests for `lib/ids.ts` cover UUID v4 accept + known-bad reject.
- Typing `/sessions/garbage` in the URL bar lands on `/sessions/new` with no console 500.
- A cancelled turn renders a terminal "Cancelled" banner via the state machine; no perpetual spinner.
- `retryCount` and `userRetries` are distinct fields with distinct UI labels.
- `rg -n "prox_session_id"` in `web/` finds only `lib/session-constants.ts`.

### 11.4 Risk + rollback

Risk: cancel racing with server `done` — one of the two terminal transitions must win. Mitigation: state machine accepts only one terminal transition; subsequent events are illegal and logged. Rollback: keep the old single-string status and the old behaviour per file.

---

## 12. Phase H — Failure-reports decision

**No invariant; cleanup of Phase E wrappers.**

### 12.1 Two paths, pick one

- **H-1 Build the triage view.** `app/admin/failure-reports/page.tsx` lists open reports, opens a detail view, offers "Mark triaged" / "Mark fixed" via the `PATCH` endpoint. Gated behind `NEXT_PUBLIC_ADMIN_ENABLED`. Playwright scenario required.
- **H-2 Delete the unused wrappers.** Remove `GET /failure-reports`, `PATCH /failure-reports/:id`, and `GET /sessions/latest` from `lib/api/`. Push a corresponding backend retirement ticket to `docs/backend-cleanup-inventory.md`.

### 12.2 Rubric

If the product team commits to a triage workflow within a quarter → H-1. Otherwise → H-2. Decision explicit in the PR description.

### 12.3 Acceptance criteria

- Zero `lib/api/*` wrappers without a caller (except endpoints explicitly marked gateway-triggered).
- If H-1: an e2e scenario exercises the triage flow against a seeded DB.

---

## 13. Phase I — Scale + perf budgets

**Invariant supported: performance budget from §3.4.**

### 13.1 Scope

**13.1.1** Thread virtualization. `@tanstack/react-virtual` (or `react-window`) for threads above N messages (proposed N = 40). Below the threshold, plain map — keeps dev overhead low.

**13.1.2** Per-part memoisation. Every part view (`TokenStreamView`, `TextView`, etc.) is `React.memo` with a stable-reference comparator on `part` (the `Message`'s immutable part instance is already stable from Phase B's builders).

**13.1.3** Per-message subscription. `useMessage(id)` subscribes via `subscribeWithSelector` so a flush that touches only message X doesn't re-render messages Y and Z.

**13.1.4** Page-image lazy load. `PageViewer` switches to IntersectionObserver-gated loading: visible pages + 2-page lookahead.

**13.1.5** Session-list paging. `/sessions?limit=N` supports `limit` only; frontend does a doubling "Show more" until the backend adds cursors (routed to backend plan).

**13.1.6** Per-turn render budget enforcement. Dev-only. `performance.mark` around the flush → commit path; warn in console when a batch exceeds 16 ms.

### 13.2 Files touched

`web/components/conversation/ConversationThread.tsx`, `web/components/conversation/MessageGroup.tsx`, `web/components/conversation/AnswerBlock.tsx`, `web/components/conversation/parts/*` (new folder with per-part views), `web/components/sources/PageViewer.tsx`, `web/components/shell/SessionSidebar.tsx`, `web/hooks/use-sessions.ts`, `web/lib/event-queue.ts` (adds performance marks), `web/store/conversation.ts` (subscribeWithSelector).

### 13.3 Acceptance criteria

- Synthetic test: 500-turn session first-paint ≤ 150 ms on a mid-range laptop; scroll holds 60 fps.
- Synthetic test: 300-page doc viewer fetches ≤ 5 pngs initially.
- Profiler snapshot: 200-token stream produces ≤ 8 commits to the streaming message subtree and 0 commits to any other message subtree.
- Dev-mode console warns on any flush-to-commit exceeding 16 ms.

### 13.4 Risk + rollback

Risk: virtualization breaks "auto-scroll to latest" during streaming. Mitigation: explicit `scrollToIndex(lastMessage)` on `token`-flush, tested via Playwright. Rollback: feature flag off virtualization while keeping batching.

---

## 14. Phase J — Versioning prep

### 14.1 Scope

**14.1.1** Split `env.ts` into `API_ORIGIN` and `API_PATH_PREFIX`. Axios baseURL composes them.

**14.1.2** Introduce `API_PATH_PREFIX_FALLBACK` optional env; when set, a `404 not_found` on the primary retries the fallback once. Used during the one-week `/api` → `/api/v1` cutover, then removed.

**14.1.3** Cross-link in `api.md` §3 which env vars to flip in which order.

### 14.2 Acceptance criteria

- `rg -n "\\/api\\/" web/` — zero hits outside `lib/env.ts`.
- Flipping `API_PATH_PREFIX` in `.env.local` propagates globally with one reload.
- The fallback shim is default-off.

---

## 15. Phase K — DX + observability

### 15.1 Scope

**15.1.1** Dev-only event inspector. A floating panel (hidden in prod builds) shows: current `AgentState` for the active turn, last 50 events (source, type, payload, transition outcome), queue depth, parseErrors. Triggered by `?inspect=1` or a keyboard shortcut.

**15.1.2** State-machine visualisation. `docs/web-state-machine.mermaid` linked from the inspector; current state highlighted.

**15.1.3** Endpoint → test coverage matrix. `docs/frontend-test-matrix.md` enumerates every `api.md` §17 endpoint and its unit / MSW / Playwright coverage. Empty cells allowed but tracked.

**15.1.4** Canonical MSW handlers. `__mocks__/handlers.ts` seeded from the curls in `api.md` §7. Tests compose from these rather than re-rolling fixtures.

**15.1.5** Structured error log. Every `AppError` with `status >= 500` or `code === "schema_mismatch"` logs to the browser console with `[prox:error]` so session-replay tooling can grep for them.

**15.1.6** Thinking-trail parse-error pill. Collapsed trail shows "3 issues" when `parseErrors[]` is non-empty; neutral colour, not red.

**15.1.7** Design-token sweep. ESLint rule flags raw Tailwind literals (`p-3`, `text-sm`) that don't flow through `lib/tokens.ts`.

### 15.2 Files touched

`web/components/dev/EventInspector.tsx` (new, dev-only), `web/components/conversation/ThinkingTrail.tsx`, `web/eslint.config.mjs` (custom rule), `web/lib/tokens.ts` (audited), `web/__mocks__/handlers.ts`, `web/lib/axios.ts`, `docs/frontend-test-matrix.md` (new), `docs/web-state-machine.mermaid` (filled out in C, linked here).

### 15.3 Acceptance criteria

- ESLint token rule reports zero violations in `components/**`.
- The matrix has coverage for every §17 endpoint (MSW at minimum; Playwright for the five user-facing flows).
- A dev build in `?inspect=1` renders a working inspector; prod builds tree-shake it.
- `[prox:error]` appears in console on a schema mismatch (manually reproduced).

---

## 16. Cross-cutting

### 16.1 Testing strategy per phase

| Phase | Unit | Integration (MSW) | E2E (Playwright) | Perf |
|---|---|---|---|---|
| A | store shrinks | — | existing scenarios green | — |
| B | contracts + builders + history row→message | fixture-based | existing scenarios green | — |
| C | every transition + every illegal transition | — | snapshot of state-driven copy | — |
| D | sse + queue + coalescing + backpressure | — | cancel mid-stream | **500-token commit count** |
| E | each wrapper | happy path + schema mismatch | existing scenarios green | — |
| F | each schema | malformed-payload path per wrapper | — | — |
| G | ids + cancelled reducer branch | stale-session 404 flow | cancel-mid-stream visible terminal | — |
| H | if H-1 units; else deletion diff | if H-1 | if H-1 | — |
| I | virtualization threshold; memo comparators | — | 500-turn smoke | **per-turn budget** |
| J | env composition | prefix switch | — | — |
| K | ESLint rule; inspector slice; parse-error pill | handlers-from-curl round-trip | — | — |

### 16.2 Review rubric (applied to every phase PR)

- The PR links the phase + section in this plan.
- Every acceptance criterion is a checkbox in the PR body, each with proof (test name, grep output, screenshot, profile).
- The PR updates `api.md` §17 if a caller moved.
- The PR updates `docs/frontend-test-matrix.md` from Phase K onward.
- `tsc --noEmit` zero errors, zero new `any`, zero new `as T` casts at public boundaries.
- The drift-gate CI passes; if Phase F or later, the naming RFC is in `merged` state.

### 16.3 Rollout + branching

- One branch per phase (`refactor/web-v4-a` through `-k`). Rebased weekly onto `main`.
- A–G are sequential. H–K land in parallel once G is merged.
- User-visible phases (C's status copy, G's cancelled banner, I's virtualization) land behind flags default-on, revertible in a hotfix.
- Non-user-visible phases (A, B, D, E, F, J) do not need flags.

### 16.4 Coordination with other plans

- `docs/agent-refactor-plan.md` — Phase A's legacy-hydration branch deletion needs a backend confirmation of zero string-content rows. Open a ticket there before A starts.
- `docs/backend-cleanup-inventory.md` — Phase H-2 and Phase E's `GET /sessions/latest` deletion queue backend retirements there.
- `docs/api.md` — §17 PR-gate rule applies to every caller-moving PR; §5 resolves via Phase F RFC.
- `docs/api-contract.md` — Phase F's registry is diffed against this doc in CI; decide ownership before merging the drift-gate script.

---

## 17. Definition of done — the v4 bar

When all seven invariants hold, the following are simultaneously true:

- `rg -n "\\bfetch\\(" web/` — hits only `lib/sse-fetch.ts`.
- `rg -n "\\bapiClient\\." web/` — hits only `lib/api/**` and the SWR fetcher.
- `rg -n "as (any|unknown)\\b" web/lib web/hooks` — zero hits.
- `rg -n "entriesV2|ConversationEntry(V2)?\\b|use-query-stream" web/` — zero hits.
- Every `lib/api/*` method is wrapped by a zod schema from `lib/schemas/*`.
- Every `lib/schemas/*` is covered by the drift gate.
- Every SSE frame flows: `sse.ts` → `events.ts` (validate) → `event-queue.ts` → reducer → store.
- Every turn has exactly one `AgentState` at a time; illegal transitions are logged, never silent.
- Every `Message` has `parts[]` and every component dispatches on `part.type`.
- Token stream produces ≤ 1 commit per 50 ms on the streaming subtree; zero commits on non-affected messages.
- A canceled turn renders a terminal banner within one flush cycle.
- Every `api.md` §17 endpoint either has a typed wrapper with a caller, or is deleted from both code and doc.
- The event inspector renders the current state machine; the parse-error pill surfaces dropped events.

This is the staff-level bar. Ship the phases in order, measure each acceptance criterion, and the system lands there.

---

## 17.9 Phase Z — task-specific diagrams (2026-04-20)

Closes the "free-form Claude Mermaid/SVG drift" gap: pre-Z the
responder handed Claude a shape directive and trusted it to plan
component names, polarities, and geometry.  Phase Z adds three
task-specific skills (`diagram_connection`, `diagram_setup`,
`diagram_technique`) that build a **deterministic `DiagramSpec`** from
retrieved evidence *before* Claude renders, so Claude's freedom is
reduced to layout + styling.

**Invariants:**

- **No new agent, no new pipeline stage.**  Everything lives in
  `output_agent.py` + `responder.py` + `verifier_agent.py` +
  three skill markdowns.
- **No new `OutputType` values.**  Connection + setup reuse
  `DIAGRAM_STRUCTURAL`; technique reuses `DIAGRAM_SPATIAL`.
- **Every spec carries a quantified `confidence`** and a
  `GroundingRef` on every field — unanchored specs can't reach
  Claude (hard gate in `validate_spec()`).
- **Claude renders, never plans content.**  Node ids, labels,
  polarities, numerics come from the spec; layout comes from
  Claude.
- **Feature-flagged rollout** — three skill flags + three
  reliability flags, each independently revertable.
- **One merge per step.**  17 merges, ≤ ~300 LOC + tests each.

**Steps:**

| Step | Scope |
|---|---|
| **Z-0a** | `_extractors/base.py` — 3-layer stack (`ExtractedField`, `GroundingRef`, `combine_extractions`, confidence math 0.90/0.65/0.45 + agreement bonus 0.10). |
| **Z-0b** | `_extractors/vocabulary.py` — 140 synonyms × 7 categories (component / polarity / direction / motion / socket_role / process / material). |
| **Z-1** | `schemas/diagram_spec.py` — Pydantic `DiagramSpec` base + `ConnectionSpec` / `SetupSpec` / `TechniqueSpec`; `Response.diagram_spec` + `Response.degraded` added. |
| **Z-2** | `output_agent.validate_spec()` — completeness + consistency + grounding gate; reason codes like `consistency:polarity_mismatch`, `grounding:page_not_retrieved`. |
| **Z-3** | Planner rule `diagram.connection` + contract (`min_spec_confidence`, `fallback_skill`). |
| **Z-4** | `_extractors/connection.py` + `build_connection_spec()` — MIG/TIG/Stick/Flux-core rosters + polarity-bearing electrode edge. |
| **Z-5** | `skills/diagram_connection.md`. |
| **Z-6** | Responder confidence ladder: `≥ 0.7` normal, `[0.4, 0.7)` degraded, `< 0.4` fallback; `_render_spec_directive()` prepends SPEC JSON to the user prompt. |
| **Z-7** | Verifier spec-grounding + semantic correctness (polarity mismatch, reversed edge, inverted step order, missing technique label). |
| **Z-8** | Targeted-retry hints for 5 Z-7 reason codes. |
| **Z-9** | `_extractors/setup.py` + setup rule + skill. |
| **Z-10** | `_extractors/technique.py` (3 parallel paths) + technique rule + skill. |
| **Z-11** | Subtype-ambiguity extension — two task-specific rules firing → clarifier. |
| **Z-12** | Frontend render ladder: degraded badge, caption-fallback (rung 2), error-context chip; Zod schema `degraded` + `spec_summary` fields. |
| **Z-13** | Observability — `trace.responder.spec` block (kind, confidence, layer_hits, nodes, edges, grounded, semantic_ok, retries); `spec.build` / `spec.validate` / `diagram.retry` loggers. |
| **Z-14** | Per-skill golden test tables — 30 JSON cases (10 connection + 8 setup + 12 technique). |
| **Z-15** | Eval metrics (8 new) + `task_specific_diagrams` thresholds + `docs/diagram_task_cluster.json` (20 rows) + `eval/snapshots/z-baseline.json`. |
| **Z-16** | Docs (this section + `api.md` + `backend-testing-plan.md` + `architecture.md`). |
| **Z-17** | Staged flag rollout — connection → setup → technique. |

**Feature flags (all default `False`):**

- `DIAGRAM_CONNECTION_ENABLED`, `DIAGRAM_SETUP_STEPS_ENABLED`,
  `DIAGRAM_TECHNIQUE_ENABLED` — skill rules.
- `DIAGRAM_SPEC_VALIDATION_ENABLED` — `validate_spec()` hard gate.
- `DIAGRAM_SEMANTIC_VERIFIER_ENABLED` — Z-7 polarity/edge/step
  checks.
- `DIAGRAM_TARGETED_RETRY_ENABLED` — Z-8 reason-coded hints.
- `DIAGRAM_SPEC_CONFIDENCE_MIN = 0.7`,
  `DIAGRAM_SPEC_CONFIDENCE_DEGRADED = 0.4` — render-ladder bands.

**What Z does not do:** no new OutputType, no multi-diagram turns,
no learned extraction, no interactive diagram editing, no
cross-session spec caching.  Still on the Claude-rendering path for
final Mermaid/SVG; the spec constrains *what* gets rendered, not
*how*.

### 17.9.1 Rollout runbook (Z-17)

Staged flag flips, each with a one-week shadow period before the
next.  Never flip two flags in the same deploy — per-kind
observability needs a clean signal.

**Pre-flight (once, before stage 1):**

1. Merge Z-0 through Z-16.  Confirm green regression.
2. Commit `eval/snapshots/z-baseline.json` — the drift guard's
   baseline.
3. Confirm `.env` has every Z flag set to `0`.  A shadow deploy
   with unflagged defaults gives us the "pre-Z behaviour" baseline.
4. Run `python -m eval.phase5_runner --dataset
   docs/diagram_task_cluster.json --json` once with all flags off
   and stash the output as the "lower bound" (all rules fall
   through to the generic diagram skill).

**Stage 1 — `DIAGRAM_CONNECTION_ENABLED=1` (day 0):**

- Flip the flag in prod env.  Leave `DIAGRAM_SPEC_VALIDATION_ENABLED`
  / `DIAGRAM_SEMANTIC_VERIFIER_ENABLED` / `DIAGRAM_TARGETED_RETRY_ENABLED`
  at `0` — enable the SKILL but not the reliability layer.
- Watch for 24 h:
  - `spec.build` log: `built=True` rate > 60%.
  - `turn.trace`: `responder.spec.kind=="connection"` on connection
    queries.
  - `diagram_connection_pass_rate` in the next nightly eval ≥ 0.90.
- If pass rate < 0.85 for two nightlies, revert
  (`DIAGRAM_CONNECTION_ENABLED=0`) and open an incident.

**Stage 2 — enable reliability layer (day 3):**

- Flip `DIAGRAM_SPEC_VALIDATION_ENABLED=1`.  Then 48 h later
  `DIAGRAM_SEMANTIC_VERIFIER_ENABLED=1`.  Then 48 h later
  `DIAGRAM_TARGETED_RETRY_ENABLED=1`.
- Per-flag watch: `spec.validate` false-positive rate < 5%;
  polarity/edge/step reason codes showing ≤ 2% of turns;
  `diagram_targeted_retry_recovery_rate` ≥ 0.60.

**Stage 3 — `DIAGRAM_SETUP_STEPS_ENABLED=1` (day ~10):**

- Same 24-h smoke, nightly eval, 48-h confirmation cycle.

**Stage 4 — `DIAGRAM_TECHNIQUE_ENABLED=1` (day ~17):**

- Final skill.  After confirmation, commit a fresh
  `eval/snapshots/z-baseline.json` with the live numbers so the
  drift guard catches future regressions.

**Kill switches (any stage):**

- Per-skill revert — flip the kind's flag to `0` and redeploy.
  Rule disappears from `_RULES`, routing falls to the
  pre-Z skill (polarity.diagram / diagram.structural /
  diagram.spatial).  Pre-Z behaviour is bit-identical.
- Reliability-layer revert — flip `DIAGRAM_SPEC_VALIDATION_ENABLED=0`
  or `DIAGRAM_SEMANTIC_VERIFIER_ENABLED=0`.  Specs still build but
  the gate/checks are dark.

**Exit criterion (Phase Z done):**

All three skill flags on, all three reliability flags on, nightly
eval meets every `task_specific_diagrams` threshold, baseline
snapshot refreshed.

---

## 17.8 Phase Y — session memory (2026-04-19)

Closes the multi-turn continuity gap: every turn before Y ran against an
empty `MemorySnapshot`. A follow-up like *"And for TIG?"* had no signal
about what was just answered, so the planner either fell back or
clarified. Phase Y adds a typed, session-scoped memory layer read
BEFORE the planner and written AFTER the verifier, with five
feature-flagged rollout switches.

**Invariants:**

- **Two hooks only** — memory reads in orchestrator Step 0,
  writes after the verifier. Retrieval / reasoner / responder / verifier
  stay pure. Source-grep tests pin this.
- **Session-scoped** — no cross-session reads. Primary privacy guarantee.
- **Feature-flagged** — every switch defaults off; production rollout is
  read → write → preferences → Claude-tool, independently revertable.
- **Deterministic** — memory versions ride on
  `_reproducibility.snapshot()` so replays see the same
  `{namespace: version}` the live turn saw.

**Steps (one merge each):**

| Step | Scope |
|---|---|
| **Y-1** | `session_memory` table + typed Pydantic content schemas (`SessionStateContent`, `DocumentContextContent`, `UserContextContent`); `MAX_CONTENT_BYTES=4096`. |
| **Y-2** | `app/agents/_memory.py` — `MemorySnapshot`, `NamespaceEntry`, in-memory backend, public `view/read/insert/patch/delete/clear` API. |
| **Y-3** | Automatic read hook in `run_turn` Step 0 — `_memory.view(session_id, deadline_ms)` with budget degrade. Turn trace gains `memory.read`. |
| **Y-4** | `_followup.detect_followup` — 5 cue classes (pronoun, referential, short-query, dangling-param, parameter-swap) with confidence 0.25/cue. |
| **Y-5** | Planner consumes memory — Path A (`memory_followup` at confidence ≥ 0.7), Path B (`memory_hint` for fallback + `last_intent`), Path C (clarification pre-fill). |
| **Y-6** | Pure rule-based `summarise_turn()` producing `SessionStateContent`. |
| **Y-7** | Automatic write hook after verifier on ACCEPT. Idempotency gate skips follow-up turns that inherited the rule. |
| **Y-8** | `document_context` namespace — backfills missing `document_id` from memory. |
| **Y-9** | Claude memory tool in the reasoner — multi-turn `tool_use` loop, cap at 3 turns, `tool_calls_count` on `ReasoningTrace`. |
| **Y-10** | `user_context.process_affinity` — 3-consecutive-setup-turn heuristic; clarify pre-fill references the affinity. |
| **Y-11** | Observability — `turn.trace.memory.{read,write,followup}` block; structured `memory.op` INFO log per read/write. |
| **Y-12** | Privacy — `GET`/`DELETE /api/sessions/:id/memory`; session DELETE cascades. `_reproducibility.snapshot()` gains `memory.versions_read`. `purge_expired(ttl_days)` retention helper. |
| **Y-13** | Eval — 7 memory metrics on `Metrics`; `session_memory` thresholds; `docs/memory_eval_cluster.json` (12 sequences / 38 turns); runner `--sequential` flag; `eval/snapshots/y-baseline.json`. |

**Feature flags (all default `False`):**

- `SESSION_MEMORY_READ_ENABLED`, `SESSION_MEMORY_WRITE_ENABLED`
- `SESSION_MEMORY_CLAUDE_TOOL_ENABLED`, `SESSION_MEMORY_PREFERENCES_ENABLED`
- Budget knobs: `SESSION_MEMORY_READ_BUDGET_MS=50`,
  `SESSION_MEMORY_WRITE_BUDGET_MS=100`, `SESSION_MEMORY_TTL_DAYS=30`.

**What Y does not do:** no cross-session aggregation, no LLM-generated
summaries (rule-based only), no durable writes outside the session
(the DB backend is a single-table FK-scoped row set).

---

## 17.7 Phase X — clarification-loop fix (2026-04-19)

Closes the chip-resume loop the user reported: *"How do I set up the
welder for the first time?"* → **Need more detail** chips → user
answers → same chips again → repeat forever.  Five bugs stacked:

1. **Bug 1 (HIGH)** — W-3's `decide_clarify` matrix regressed the
   pre-W planner behaviour.  Fallback-sourced plans with low
   confidence were auto-clarifying instead of proceeding with the
   general skill.  Every rule-miss turn became a chip prompt.
2. **Bug 2** — Planner rule-miss on "how do I set up" paraphrases
   (only "how to set up" matched; "how do I set up" did not).
3. **Bug 3** — Frontend chip answers sent as standalone turns,
   dropping the original question's context.
4. **Bug 4** — `_SETUP_MATERIAL_RE` missed common parameter tokens
   (24 gauge, 240 VAC, process names) so chip-resumed queries still
   didn't route cleanly.
5. **Bug 5** — No planner rule covered first-time / onboarding
   queries at all.  The entire cluster fell into general fallback.

**Fix order** (one merge per step):

| Step | Scope |
|---|---|
| **X-1** | `_clarify.decide_clarify` 5-signal matrix; `source="fallback"` suppresses clarify via new `fallback_proceed` row.  One-line-revert-safe. |
| **X-2** | New `setup.first_time` planner rule + contract (FLOWCHART, `requires_reasoning=True`, `generative_grounding="soft"`). |
| **X-3** | Widen `setup.flowchart` (how-do-I / how-can-I / how-should-I paraphrases); widen `_SETUP_NOUN_RE` (configure / install / assemble + "set up" two-word form); narrow `_SETUP_MATERIAL_RE` to strong material tokens + add gauge / voltage paraphrases.  Re-order rules: setup.flowchart runs above setup.for_material. |
| **X-4** | Conditional `run_configurator` on `setup.first_time` — parameterised onboarding turns require the configurator data_hit; pure onboarding ("just got it") does not. |
| **X-5** | Machine-readable chip tokens — each chip fragment carries a `[key=value]` suffix (process=TIG, material=mild_steel, thickness=24_gauge, voltage=240VAC) alongside the prose. |
| **X-6** | `AnswerBlock` composes chip resubmit = original question + fragment on first click; subsequent clicks append fragment only (`composeChipResubmit` helper + per-message `useRef` dedupe). |
| **X-7** | `docs/onboarding_eval_cluster.json` + 2 new eval metrics (`fallback_clarify_rate ≤ 0.05`, `onboarding_route_accuracy ≥ 0.95`).  Seed includes the exact user-repro query as a regression anchor. |
| **X-8** | This entry + `SUMMARY.md` row + `docs/retrieval-health-audit.md` B-1 closed. |

**What Phase X refused to do:**
- No re-architecting of the clarify matrix — one row added, not a redesign.
- No LLM planner fallback on low confidence — stays a reserved escape hatch per Phase V.
- No new skill file for first-time setup — reuses `setup.md`.
- No aggressive pre-parse of chip tokens in the planner — existing regex coverage via `_CONFIGURATOR_PARAM_RE` + `_SETUP_CHIP_TOKEN_RE` is sufficient.

**Key trace signatures post-fix:**
- `planner.matched_rule = "setup.first_time"` on the user's repro (was `null`).
- `planner.source = "rule"` (was `"fallback"`).
- `clarify.decision = "suppress"` with `reason = "fallback_proceed"` or `"ok"` (was `"ask"`).
- Chip-resumed turn: `tools.invoked` contains `run_configurator` (was empty).

**Backend after Phase X: 950 passed / 0 failed / 4 skipped.**
**Frontend after Phase X: 636 passed / 0 failed / 4 skipped.**

See `web/tests/logs/SUMMARY.md` → "Phase X" for row-level details.

---

## 17.6 Phase V — execution-engine + verifier promotion (2026-04-19)

Promotes the agent pipeline from `intent → skill → tool → artifact`
to `plan → tools → evidence → reasoning → artifact → verification →
verdict`. Treats reasoning as an opt-in stage, makes the verifier
enforce the planner's execution contract (artifact shape + tool
invocation), surfaces the contract on the wire as new TOKEN/REDO
copy, adds eval coverage, and pins the SSE event order.

The split into seven sub-phases mirrors the verification cadence
(`docs/backend-testing-plan.md §14`): each sub-phase ships with its
own test file so the refactor can be advanced or rolled back at
sub-phase granularity.

### V-1 — Plan flags + rule-contract table

- New fields on `Plan`: `requires_data_tool`, `required_tool_names`,
  `requires_reasoning`, `expected_artifact_type`. Without these the
  verifier can't tell a turn that legitimately omitted a data tool
  (general retrieval) from one that skipped a required lookup
  (duty-cycle without `run_calculator`).
- New `RuleContract` dataclass + `_RULE_CONTRACTS` table in
  `app/agents/output_agent.py`, keyed by the planner's matched rule
  name. The planner reads `contract_for(decision.matched_rule)` and
  propagates the four flags into `Plan`. Default no-op contract
  preserves the old behaviour for unmatched / fallback rules.
- New `Verification.shape_ok` / `tool_ok` (default True so unmodified
  call sites stay accept-by-default).
- 8 tests in `tests/agents/test_planner_contract.py`.

### V-2 — Three new skills + SPECS routing

- `app/skills/reasoning.md` (`token_cap: 500`) — opt-in thinking
  trace; output schema `{summary, key_points[]}`; ≤ 80 words total.
- `app/skills/verification.md` (`token_cap: 300`) — reserved for the
  future LLM-refine path so a later phase can flip `use_llm_fallback`
  without a new skill file.
- `app/skills/specs.md` (`token_cap: 600`) — single-entity spec
  queries (vs `specs_compare.md` for multi-entity). Phase V flips
  `_INTENT_TO_SKILL[SPECS]` from `general.md` → `specs.md`; the
  Phase-U `TABLE → specs_compare.md` override survives unchanged.

### V-3 — Verifier: artifact-shape + tool-invocation checks

- New canonical shape inference in
  `app/schemas/artifact_normalise.py`: `shape_for_output_type()` and
  `payload_matches_output_type()`. Single source of truth used by
  both verifier and normaliser — eliminates the drift that earlier
  phases papered over with per-call-site coercion.
- `_artifact_shape_check(response, plan)` — short-circuits to True
  when `plan.expected_artifact_type is None`; otherwise rejects
  missing artifacts (`artifact_missing:<type>`) or shape mismatches
  (`artifact_shape_mismatch:<type>`).
- `_tool_invocation_check(plan, evidence)` — short-circuits to True
  when `plan.requires_data_tool is False`; otherwise checks that
  every entry in `plan.required_tool_names` produced a matching
  `Evidence.data_hits[]` row. Reports the alphabetically-first
  missing tool so the tag is deterministic across retries
  (`tool_not_invoked:<tool_name>`).
- `_decide_action()` precedence: `safety → thin → shape → tool →
  grounded → accept`. Shape and tool failures share the same
  `VERIFIER_MAX_REDOS` cap as the existing ungrounded-spans path —
  no indefinite loops.
- `build_redo_hint()` extended with two new branches so the
  responder's redo prompt names the specific OutputType (for shape)
  or tool (for invocation) it needs to fix.
- 16 tests in `tests/agents/test_verifier_shape_and_tool.py`.

### V-4 — Frontend verdict-reason copy

- `ErrorBlock::friendlyMessage` learns two new reason families:
  `artifact_shape_mismatch:` / `artifact_missing:` →
  *"The answer's structured artifact didn't match the expected
  shape. Click Retry."*; `tool_not_invoked:<tool>` names the missing
  tool inline.
- `RedoIndicator` accepts a `reason` prop and chooses copy by
  reason family (`Reformatting the artifact…`, `Re-running a
  required lookup…`, default `Correcting ungrounded content…`); the
  reason is exposed on a `data-redo-reason` attribute for telemetry.
- `AnswerBlock` forwards `verdict?.reason` into `RedoIndicator`.
- 8 tests across `ErrorBlock.test.tsx` (3) + new
  `RedoIndicator.test.tsx` (5).

### V-5 — Reasoning stage (opt-in, contract-driven)

- New `app/agents/reasoner.py` — `ReasoningTrace{summary,
  key_points, source, elapsed_ms}` + `reason(plan, evidence,
  question)` entry point; runs `reasoning.md` via
  `_llm.call_tool_use` with the `submit_reasoning` tool schema.
  Every failure mode (LLM error, malformed output, missing skill,
  thin evidence) returns an empty trace so the orchestrator can
  treat reasoning as best-effort.
- Orchestrator wires the reasoner under
  `_budget.stage("reasoning")` (new `STAGE_BUDGETS_MS["reasoning"] =
  400`) when `plan.requires_reasoning`. The trace is emitted as a
  `TOKEN` event with `payload.stage="reasoning"` between EVIDENCE
  and the responder loop, and forwarded to the responder via the
  existing `hint` kwarg so the answer reflects it. On verifier REDO
  the reasoning hint is preserved alongside the verifier's hint.
- Frontend `MessagePart` union extended with `ReasoningPart`;
  reducer routes `TOKEN(stage="reasoning")` to a dedicated
  reasoning part instead of folding it into the prose body.
- `ThinkingTrail` renders a "reasoning" row with the summary +
  bullet key points + source/elapsed footer.
- 20 tests across reasoner (10), orchestrator-reasoning (5),
  reducer (3), ThinkingTrail (2).

### V-6 — Event-order test + eval metrics

- `eval/phase5_runner.py::Metrics` gains three Phase-V metrics:
  - `tool_usage_accuracy` — over turns whose plan declared
    `requires_data_tool`: share where every required tool produced
    a `data_hits[]` row.
  - `artifact_shape_accuracy` — over turns whose plan declared
    `expected_artifact_type`: share where the responder's payload
    matched the canonical shape.
  - `verification_trigger_rate` — share of turns where the verifier
    actually ran (catches coverage regressions when more turns
    short-circuit to clarify or fall back).
- `eval/thresholds.json` adds an `execution_contract` block with
  the corresponding minimums (≥ 0.95 / ≥ 0.95 / ≥ 0.85).
- New `tests/agents/test_event_order_contract.py` pins the canonical
  SSE event order — a regression that swaps EVIDENCE and TOKEN
  would break the UI without breaking any single-event test.
- `docs/api.md §8.8` documents the contract: anchor sequence, branch
  variants (REDO, BLOCK, CLARIFICATION, planner clarify, responder
  failure), and the 5 invariants the test enforces.
- 3 tests in `test_event_order_contract.py`.

### V-7 — Docs + SUMMARY

- This entry, plus `web/tests/logs/SUMMARY.md` "Phase V" row.
- `docs/backend-testing-plan.md §14.2` — TODO: add Phase-V row noting
  reasoner / verifier-shape / verifier-tool / event-order test files.

**Backend after Phase V: 701 passed / 0 failed / 4 skipped.**
**Frontend after Phase V: 598 passed / 0 failed / 4 skipped.**

See `web/tests/logs/SUMMARY.md` → "Phase V" for row-level details.

---

## 17.5 Phase U — comparison / table artifact (2026-04-19)

Closes the bug where *"Compare MIG, TIG, and Stick welding
specifications."* returned prose instead of a structured table. The
system had six artifact shapes; none was expressive enough for a
multi-column comparison grid. Phase U adds the seventh shape —
`table` — and the routing, prompt, schema, renderer, and hydrator to
make it work end-to-end.

- **§6.6** of `docs/api.md` extended with the canonical `table` shape
  + row-width invariant.
- **Backend enum** (`app/schemas/agent.py`): new `OutputType.TABLE`.
- **Normaliser** (`app/schemas/artifact_normalise.py`): `_normalise_table_payload`
  enforces row-width invariant, coerces non-string cells, drops
  misaligned rows with `[prox:error] reason=table_row_width`.
- **Planner** (`app/agents/output_agent.py`): new `specs.comparison`
  rule placed high in `_RULES` so "compare X and Y" wins over
  duty_cycle / setup / specs rules.
- **Planner skill override** (`app/agents/planner.py`): `TABLE`
  output_type → `specs_compare.md` skill.
- **New skill** `app/skills/specs_compare.md` — `preferred_output:
  table`, `token_cap: 1000`, canonical attribute ordering for welding
  comparisons.
- **Responder directive** (`app/agents/responder.py`): new `table`
  branch with three-key canonical shape + alternative wrapping keys
  explicitly discouraged.
- **Frontend zod** (`web/lib/events.ts`): `TableArtifactPayloadSchema`
  + eighth variant in `AgentArtifactSchema`.
- **Frontend renderer** `web/components/artifacts/TableArtifact.tsx`:
  semantic HTML table, defensive row-width check.
- **ArtifactRouter** `case "table"` dispatch.
- **Hydrator** (`web/store/history-hydrate.ts`): `table` joins the
  dict-decode branch; legacy JSON-stringified payloads still decode.
- **Tests**: ~40 new: normaliser + schema + planner + skill +
  renderer + router + event-schema + hydrator + Playwright
  `28-comparison-table`.

See `web/tests/logs/SUMMARY.md` → "Phase U" for row-level details.

---

## 17.4 Phase T — artifact shape alignment (2026-04-19)

Closes the reload-500 + blank-flowchart regression that surfaced
after Phase S made the responder produce real Mermaid output.  Three
boundaries disagreed on the artifact wire shape; the Phase T plan
aligned them on the canonical shape documented in `docs/api.md §6.6`.

- **§6.6 + §6.6.1** of `docs/api.md` rewritten to spell out the
  canonical `content` type per `artifact_type` (str for
  flowchart/diagram/text; dict for calculator/configurator/card) and
  document the normalisation contract at the orchestrator boundary.
- **New helper** (`app/schemas/artifact_normalise.py`): single
  `normalise_artifact(output_type, payload)` that unwraps Claude's
  dict-wrapped strings, passes dict-shape variants through, and logs
  a `[prox:error] code=artifact_shape_mismatch` line whenever it has
  to coerce — dashboards can count prompt drift.
- **Orchestrator emit + persist**: `_response_event_payload` (SSE) and
  `orchestrator_stream_query` (DB write) both route `response.artifact_payload`
  through the normaliser before shipping.
- **Directive tightening** (`app/agents/responder.py`): the
  flowchart/diagram directive now tells Claude to use
  `artifact_payload.content` (string) and explicitly *not* the
  `mermaid` wrapping key.  The normaliser keeps accepting `mermaid`
  for defence in depth.
- **Schema widening** (`app/schemas/query.py`): `Artifact.content` is
  now `str | dict` — matches the canonical shape.  `list`, `int`,
  `bool`, `float` still rejected so future drift fails at this
  boundary.
- **Frontend hydrator** (`web/store/history-hydrate.ts`): flowchart
  and diagram branches now unwrap legacy dict-wrapped strings
  (`{mermaid: …}` / `{content: …}` / `{source: …}`) so pre-Phase-T
  rows still render on reload.
- **Tests**: 14 normaliser + 5 updated directive + 2 orchestrator
  event + 8 schema + 3 hydrator + 1 Playwright `27-flowchart-live-render`.

See `web/tests/logs/SUMMARY.md` → "Phase T" for row-level details.

---

## 17.3 Phase R — responder resilience + routing (2026-04-18)

Closes the "step-by-step flowchart for setting up the welder" bug
where the UI showed the canned `"I couldn't produce a verified
answer"` paragraph with a Medium-confidence badge instead of a real
answer or a useful error. Six-phase mini-plan landed together.

- **§8.2** of `docs/api.md` extended: `error` event payload documents
  the new `code` / `reason` / `retryable` shape.
- **Config** (`app/config.py`): new `ANTHROPIC_MODEL` env override
  (default `claude-haiku-4-5-20251001`). Removed hardcoded
  `claude-haiku-4-5` literals from `app/agents/_llm.py` and
  `app/services/ingestion/page_structurer.py`.
- **LLM client** (`app/agents/_llm.py`): new `ToolCallResult` +
  `tool_call_detailed` / `call_tool_use_detailed` surface that
  observes `response.stop_reason` and `response.usage`. Every call
  emits an `llm.tool_call` structured INFO line. Legacy `tool_call`
  signature preserved for back-compat.
- **Responder** (`app/agents/responder.py`): widen-and-retry on
  `max_tokens` truncation (budget capped at 2048) before falling
  back; tags the fallback with a precise reason code
  (`responder_max_tokens` / `_api_error` / `_no_tool_use` /
  `_unavailable`).
- **Orchestrator** (`app/agents/orchestrator.py`): when the responder
  returns the fallback, emit `EventType.ERROR` with
  `code=llm_unavailable` + `reason=<tag>` + `retryable=true` and skip
  the verifier. No more silent canned paragraph.
- **Planner** (`app/agents/output_agent.py`): new `setup.flowchart`
  rule catches "flowchart" / "step-by-step" / "procedure" / "setup
  guide" queries and routes to `Intent.SETUP` + `OutputType.FLOWCHART`
  with `setup.md` (token_cap 700). `_SETUP_MATERIAL_RE` broadened to
  include equipment nouns (`welder`, `machine`, `equipment`, `unit`,
  `torch`, `gun`).
- **Persistence** (`app/routers/sessions.py`): error-turn rows now
  annotate `agent_source = "orchestrator_error"`.
- **Frontend**: reducer already handled `error` events correctly (Phase
  P heritage). One new reducer test confirms the R-3 payload shape.
  Two new Playwright specs: `25-responder-fallback-errors` and
  `26-setup-flowchart-routing`.
- **Tests added**: 4 LLM config + 5 truncation + 5 responder retry +
  4 orchestrator error-path + 13 flowchart routing + 3 observability
  = **34 new backend tests**, +1 reducer test, +2 Playwright specs.

See `web/tests/logs/SUMMARY.md` → "Phase R" for row-level details.

---

## 17.2 Phase Q — conversation-history fidelity (2026-04-18)

Post-v4 fix, six-phase mini-plan landed in one session. Pre-fix, reloading
a session reset the ThinkingTrail to a hardcoded stub (intent=general,
skill=general.md, no tools/evidence/verdict).

- **§6.5** of `docs/api.md` extended: `SessionQueryHistoryItem` now
  carries `plan`, `verdict`, `tool_calls`, `evidence`, `skill_used`,
  `event_log` (all nullable for pre-Phase-Q rows).
- **Backend schema** (`app/models/schema.py`): four new idempotent
  `ADD COLUMN` migrations on `session_queries` — `tool_calls`,
  `evidence`, `skill_used`, `event_log`.
- **Backend persistence** (`app/routers/sessions.py::orchestrator_stream_query`):
  INSERT now includes the four new fields. `tool_calls` pairs each
  `tool_start` with its matching `tool_end` ok flag. `event_log`
  populates only when `PROX_PERSIST_EVENT_LOG=1`.
- **Backend read** (`app/routers/sessions.py::list_session_queries`):
  SELECT extended; `SessionQueryHistoryItem` response fields added.
- **Frontend hydrator** (`web/store/history-hydrate.ts`): full rewrite.
  When `event_log` present, replay through the same reducer the live
  path uses — byte-identical parity. Otherwise synthesise plan +
  tool_start/end pairs + evidence + summary token + artifact + verdict
  + done. `legacyToAgentArtifact` decode failure now records an
  `artifact_shape_unrecognised` parseError + `[prox:error]` log line
  instead of silently dropping.
- **Frontend wire type** (`web/store/conversation.ts::HistoryQuery`):
  added `plan / verdict / tool_calls / evidence / skill_used /
  event_log / confidence / pages_cited`, all optional.
- **Tests**: 7 new hydrator tests, 5 new `ThinkingTrail` parity tests,
  3 observability tests, Playwright spec `24-history-thinking-trail`.

See `web/tests/logs/SUMMARY.md` → "Phase Q" for the row-level changes.

---

## 17.1 Phase P — `answer_text` protocol-gap fix (2026-04-18)

Post-v4 bug fix, landed as a 6-phase mini-plan. The orchestrator's
final `token` / `artifact` summary event did not carry the answer
body; frontend reducer had nothing to promote on `done`; UI rendered
blank until reload.

- **§8.2** of `docs/api.md` extended: `token` and `artifact` payloads
  now document `answer_text`.
- **Backend** (`app/agents/orchestrator.py::_response_event_payload`)
  always emits `answer_text`.
- **Frontend** (`web/lib/events.ts`, `web/store/conversation-reducer.ts`):
  token summary variant lands directly as a `text` part; artifact
  event with `answer_text` lands both the artifact and the text;
  `done` without a renderable part records `done_without_body` parse
  error + `[prox:error]` log line.
- **UI guard** (`web/components/conversation/AnswerBlock.tsx`):
  `DoneVariant` shows an amber "Answer not received — Reload" pill
  when `answerText === "" && !artifact`.
- **Tests**: 2 orchestrator tests, 4 reducer tests, 4 schema tests,
  2 AnswerBlock tests, 2 observability tests, 2 Playwright specs
  (`22-answer-text-live`, `23-answer-text-with-artifact`).

See `tests/logs/SUMMARY.md` → "Phase P" for the row-level changes.

---

## 18. What v4 still does not do (for honesty)

- Does not add SSR for the chat route. Still client-rendered inside the session layout.
- Does not introduce WebSockets. SSE is the transport for now.
- Does not change auth. Single-user, `X-API-Key`, as-is.
- Does not introduce a background worker. All event processing is on the main thread (the 50 ms batching is the relief valve). A worker-based pipeline is a future upgrade routable in a v5 if needed.
- Does not re-skin. Layout and visual language are v2's, audited but not redesigned.
- Does not rewrite the state library. If Zustand ever limits us, that is a v5 conversation.

---

## 19. Maturity ladder — where v4 lands the codebase

| Level | Signals |
|---|---|
| Beginner | Raw UI + API calls, inline state. |
| Intermediate | Hooks, per-feature stores. |
| Advanced | SSE streaming + discriminated-union stores. |
| **Senior** | **v3 landed: unified architecture + lifecycle control, no duplication paths.** |
| **Staff+** | **v4 target: invariant-driven with an enforced event pipeline, enforced state machine, explicit message contract, and drift-proof validation.** |

v4's premise is that shipping the seven invariants — and making the system fail loudly when any is violated — is the difference between "works for real users" and "feels built by a platform team."

---

*Authored: 2026-04-18. Supersedes `docs/web-refactor-plan-v3.md`. When a phase scope changes, edit the section inline, update the acceptance criteria, and route a review before starting the PR. Phases are sequenced for a reason; do not start D without C merged, do not start F without B merged.*

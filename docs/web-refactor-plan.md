# Web Frontend Refactor Plan (v2 — edge UX closed)

Branch this lands on: `refactor/web-v2` (a continuation of `refactor/agent-v2`'s backend work).
Goal: bring the Next.js frontend into parity with the Phase 1–5 backend — typed event streams, trust UX as default, production-grade edge UX (empty / error / loading / mobile / design tokens), legacy rendering paths deleted.

This document is a migration plan, not a redesign. Every section names the files that move, split, or are deleted, plus numeric exit criteria per phase.

---

## 0. Gap-closure map

| Gap | Section | Deliverable |
|---|---|---|
| Two parallel streams (legacy + orchestrator) | §5 | Delete `use-query-stream`; `use-agent-stream` is the only path |
| `artifact.content` is a stringified JSON blob | §6 | Typed discriminated union on the wire; renderers consume objects |
| `Source[]` vs `QueryMatch[]` impedance mismatch | §7 | Unified `Citation` model; one source-of-truth type in `lib/types.ts` |
| Phase-5 components exist but aren't default UX | §8 | `ConfidenceBadge`, `ThinkingTrail`, `ClarificationCard`, `FeedbackButtons` land in `AnswerBlock` |
| No runtime DTO validation | §9 | Zod schemas at the SSE parse boundary + the fetch boundary |
| No click-to-source / bbox highlight | §10 | `PageViewer` with `source_region` rendering |
| Legacy `Artifact` shape lingers in types + stores | §11 | Delete `Artifact` string-content type; stores carry `AgentArtifact` |
| Redirect timing on `/` is fragile | §4 | Server-resolved redirect via middleware, not a `useEffect` |
| **No first-screen UX (empty state, onboarding, example prompts)** | **§17** | **`EmptyState` with welding-domain suggested prompts; rendered on first load + whenever the thread is empty** |
| **Error UX undefined (no retry, no partial failure render)** | **§18** | **`ErrorBlock` component; typed `error` event handling; retry plumbing in `use-agent-stream`** |
| **Loading states only cover mid-stream (no pre-first-token UX)** | **§19** | **`AnswerSkeleton` → `ThinkingChips` → `TokenStream` three-stage progression** |
| **Desktop-only layout; no mobile behavior** | **§20** | **Breakpoint-driven layout: sidebar → `Drawer`, source rail → `Sheet`, artifacts → full-width** |
| **Inconsistent spacing, typography, colors across components** | **§21** | **`lib/tokens.ts` design-token module; Tailwind config reads from it; every touched component consumes tokens** |

Sections §1–§3 set the architecture. §4–§11 close the backend-parity gaps. §12–§15 cover phasing, testing, risks, layout. §17–§21 close the edge-UX gaps.

---

## 1. Why refactor

The scout turned up four structural problems and five edge-UX gaps:

**Structural**

1. **Duality of streams.** Both `use-query-stream` (legacy answerer) and `use-agent-stream` (Phase-5 orchestrator) exist side by side. Neither is default. Every feature we add has to be dispatched in two places, and the conversation store has to accept both shapes.
2. **Stringified JSON artifacts.** The Responder emits typed payloads but the transport layer JSON-encodes them into `artifact.content` so the frontend has to do a blind `JSON.parse` + duck-type check to decide which renderer to use. That was a pragmatic Phase-5 shim — it's not where we want to land.
3. **Trust UX built but idle.** `ConfidenceBadge`, `ThinkingTrail`, `ClarificationCard`, `FeedbackButtons` were shipped in Phase 5 with clean props and no integration. Until they appear next to every answer they aren't helping users trust the system.
4. **No runtime validation.** Backend DTO types are trusted but not verified — a sloppy SSE payload will crash the SSE parser or silently break a renderer. The backend has invested heavily in contract safety; the frontend ignores the guard rails.

**Edge UX**

5. **First screen is a blank rectangle.** A new user lands on `/sessions/new` with no hint about what to ask. For a domain-specific tool (welding manuals), the empty state is the first opportunity to teach.
6. **Errors silently disappear.** The reducer has an `error` status but no component renders it. If the backend drops a stream halfway, the user sees a spinner that never resolves.
7. **Loading is a single state.** Today it's "spinner" → "streaming text". There's nothing between send and first-token, so queries that take ≥ 500 ms feel broken.
8. **Mobile is an afterthought.** The sidebar is 240px and always visible. The source panel is an inline toggle. Below 768 px the layout breaks.
9. **Inconsistent spacing + colours.** Phase-5 components were authored with `p-4`, `p-3`, `p-2.5`, arbitrary `text-sm` vs `text-xs`. Dark-mode overlays differ by component. The design looks homemade the moment any two new components are adjacent.

Fixing all nine is the prerequisite to deleting the legacy answerer on the backend (Phase 6 of `agent-refactor-plan.md`).

---

## 2. Target architecture

### 2.1 Layered model

```
┌─────────────────────────────────────────────────────────────────────┐
│ app/ pages — thin, delegate to views                               │
├─────────────────────────────────────────────────────────────────────┤
│ views (ConversationView, SessionSidebar, Workspace)               │
├─────────────────────────────────────────────────────────────────────┤
│ composite components (MessageGroup, AnswerBlock, InputBar, ...)    │
├─────────────────────────────────────────────────────────────────────┤
│ leaf components (ConfidenceBadge, ThinkingTrail, PageViewer, ...)  │
├─────────────────────────────────────────────────────────────────────┤
│ hooks (use-agent-stream, use-session, use-pipeline-stream, ...)    │
├─────────────────────────────────────────────────────────────────────┤
│ stores (conversation, session, documents, ui) + lib/api            │
├─────────────────────────────────────────────────────────────────────┤
│ lib/types.ts (Zod-validated) + lib/tokens.ts (design system)       │
└─────────────────────────────────────────────────────────────────────┘
```

Nothing new structurally. The refactor shrinks each layer, not expands it. `lib/tokens.ts` (new) is the only addition to the bottom layer.

### 2.2 Message reducer (the single new idea)

Today `use-query-stream` pushes per-event updates into the conversation store via imperative setters. We replace that with a **pure reducer** the hook feeds:

```
(entry: ConversationEntry, event: AgentEvent) -> ConversationEntry
```

Every handler — the hook, an SSR replay, a golden-frame test, the error-retry path — funnels through the same reducer. That lets us:

- Replay a saved event stream to recreate an entry byte-for-byte (useful for debugging a reported failure).
- Unit-test entry shape transitions without mounting React.
- Guarantee the same visual state whether the events arrive over the wire or are loaded from the history endpoint.

### 2.3 Single source of typed event truth

`lib/types.ts` owns the union. `lib/events.ts` (new) owns the Zod schemas that validate each event at the SSE boundary. Every component that inspects an event takes a typed narrow — no more `ev.payload as any`.

### 2.4 Design-token contract

`lib/tokens.ts` (new) is the sole source of truth for spacing, typography, colour, radius, and elevation. Tailwind's config extends from these tokens so utility classes resolve to the same values. See §21 for the full table.

---

## 3. Component inventory: what moves, stays, dies

| Current file | Fate | Notes |
|---|---|---|
| `hooks/use-query-stream.ts` | **Delete** (Phase 3) | Dual-stream retired |
| `hooks/use-agent-stream.ts` | **Keep** | Becomes the only hook; extended with the message reducer, retry, and abort |
| `components/conversation/AnswerBlock.tsx` | **Rewrite** | Hosts ConfidenceBadge, ThinkingTrail toggle, FeedbackButtons, citation superscripts, error + skeleton + thinking-chip states |
| `components/conversation/MessageGroup.tsx` | **Keep**, slim | Pure composition; no stream-state peeking |
| `components/conversation/ConversationThread.tsx` | **Keep** | No behavior change |
| `components/conversation/InputBar.tsx` | **Extend** | Accept follow-up fragment from `ClarificationCard.onChoose`; mobile full-width at sm breakpoint |
| `components/conversation/SourcesToggle.tsx` | **Replace** | Becomes `<SourceRail/>` — always visible as right-rail drawer on desktop, `Sheet` modal on mobile |
| `components/conversation/EmptyState.tsx` | **Rewrite** | Welding-domain suggested prompts + onboarding (§17) |
| `components/conversation/AnswerSkeleton.tsx` | **New** | Pre-first-token skeleton (§19) |
| `components/conversation/ThinkingChips.tsx` | **New** | Tool chips that animate in as `tool_start` events arrive (§19) |
| `components/conversation/ErrorBlock.tsx` | **New** | Error-state UI with retry button (§18) |
| `components/sources/SourcePanel.tsx` + `SourceCard.tsx` | **Keep**, retype | Consumes `Citation[]` instead of `QueryMatch[]` |
| `components/sources/SourceRail.tsx` | **New** | Desktop right rail / mobile `Sheet` wrapper |
| `components/sources/PageViewer.tsx` | **New** (Phase 5) | Full-page screenshot + bbox highlight for `source_region`; `Dialog` on desktop, fullscreen `Sheet` on mobile |
| `components/artifacts/ArtifactRouter.tsx` | **Simplify** | Consumes `AgentArtifact` directly — no `JSON.parse` fallback; honours mobile full-width |
| `components/artifacts/ReactArtifact.tsx` | **Delete** (Phase 6) | Unsafe JSX eval; no path needs it once artifacts are typed |
| `components/artifacts/MermaidArtifact.tsx` | **Keep** | Consumes `.content: string` — already typed |
| `components/artifacts/CalculatorArtifact.tsx` | **Keep** | Already typed |
| `components/artifacts/ConfiguratorArtifact.tsx` | **Keep** | Already typed |
| `components/artifacts/CardArtifact.tsx` | **Retype** | Accept `CardArtifactPayload` rows instead of string |
| `components/artifacts/ClarificationCard.tsx` | **Promote** | Mounted directly in `AnswerBlock` when plan emits `CLARIFICATION` |
| `components/conversation/ConfidenceBadge.tsx` | **Promote** | Rendered next to every answer header |
| `components/conversation/ThinkingTrail.tsx` | **Promote** | Mounted under every answer; toggleable via UI store |
| `components/conversation/FeedbackButtons.tsx` | **Promote** | Mounted in `AnswerBlock` footer |
| `components/shell/SessionSidebar.tsx` | **Extend** | Mobile `Drawer` variant at md breakpoint (§20) |
| `store/conversation.ts` | **Rewrite** | `entries[]` holds `ConversationEntry` with event log + reducer-derived view |
| `store/ui.ts` | **Extend** | `thinkingTrailOpen`, `rightRailCollapsed`, `sidebarOpen` (mobile) |
| `lib/types.ts` | **Extend + purge** | Add `Citation`, `ConversationEntry`, `AgentArtifact` union; delete legacy `Artifact` and `Source` |
| `lib/events.ts` | **New** | Zod schemas for every event |
| `lib/citations.ts` | **New** | Citation marker parser (turns `[1]` in answer markdown into clickable spans) |
| `lib/tokens.ts` | **New** | Design tokens (§21) |
| `lib/prompts.ts` | **New** | Curated welding-domain suggested-prompt list (§17) |
| `tailwind.config.ts` | **Extend** | Theme derived from `lib/tokens.ts` |
| `app/page.tsx` redirect | **Move to `middleware.ts`** | Resolve session at the edge; no client useEffect flicker |

---

## 4. Routing + redirect hardening

The current `/` redirect reads `localStorage` in a `useEffect` on mount. It works but flickers and breaks SSR.

**Change.** Move the logic to `middleware.ts`:

- Read the `prox_session_id` cookie (already set by the store today).
- If set, rewrite to `/sessions/{id}`.
- If not, rewrite to `/sessions/new`.
- Leave the client-side fallback intact for users with JS-only state.

Files touched: `middleware.ts` (new), `app/page.tsx` (becomes a server component that only serves the cookie-less fallback path).

Exit criterion: the initial route decision happens server-side; no route flicker in a clean-cookie browser test.

---

## 5. Single streaming path

### 5.1 Migration

1. Keep `use-agent-stream.ts` as the only hook. Delete `use-query-stream.ts`.
2. Mount the hook inside `ConversationView`. Entries are created in a `pending` state on send and progressively mutated by the reducer.
3. The legacy `useConversationStore.updateEntry()` method is replaced with `applyEvent(entryId, event)`.
4. The hook exposes a `retry(entryId)` action that re-runs the same `send` against the last question — the reducer then replaces the failed entry in place.

### 5.2 Reducer rules (one file: `store/conversation-reducer.ts`)

| Event | Effect on the ConversationEntry |
|---|---|
| `plan` | `entry.plan = payload`; `entry.status = "planning"` |
| `tool_start` | append to `entry.tools`; `entry.status = "retrieving"` |
| `tool_end` | mark tool `ok` |
| `evidence` | `entry.evidence = payload` |
| `token` | append to `entry.answer`; `entry.status = "streaming"` |
| `artifact` | `entry.artifact = payload` |
| `verdict` | `entry.verdict = payload`; downgrade `entry.confidence` if `action === "redo"` / `degraded_stages.length > 0` |
| `redo` | toggle `entry.redoInFlight = true` and clear partial answer buffer |
| `block` | set `entry.status = "blocked"`; `entry.answer = ""` (safety-only response replaces it) |
| `clarification` | set `entry.status = "clarification"`; `entry.clarification = payload` |
| `done` | set `entry.status = "done"`; persist event log for replay |
| `error` | set `entry.status = "error"`; attach `{message, retryable: boolean}` |

The reducer is **pure** and lives in its own file with 100% test coverage.

### 5.3 Entry status machine

```
    pending ──► planning ──► retrieving ──► streaming ──► done
       │           │             │              │
       │           │             │              └──► blocked
       │           │             │
       │           │             └──► clarification (terminal)
       │           │
       │           └──► clarification (terminal)
       │
       └──► error (retryable) ─────────────retry()──► pending
```

Every status maps to a single visible component variant (§18, §19). Transitions are tested per-arrow in the reducer suite.

### 5.4 Persistence

On `done`, the hook optionally POSTs `{session_id, query_id, events}` to `/api/sessions/{id}/events` (new, Phase-6 backend). Not required for Phase 5 — entries only live in-memory during the session — but the data shape is designed for it.

Exit criterion: the entire conversation flow runs through `use-agent-stream` + the reducer. `use-query-stream.ts` is deleted. No file imports `SessionQueryResponse` as a live type; it only survives in the history shim.

---

## 6. Typed artifacts end to end

Today's data path:

```
Responder  →  {artifact_payload: {...}}   (typed dict)
     ↓
Orchestrator SSE   →  data: {"type":"artifact", "payload":{...}}   (typed JSON)
     ↓
Shim (sessions.py query_stream)    →   stringifies into artifact.content   ❌
     ↓
Frontend tryParsePayload()         →   reverses the stringification       ❌
```

**Change.** Drop the shim's JSON-stringify step. SSE payloads carry the typed object directly. `AgentArtifact.content` becomes a discriminated union:

```
type AgentArtifact =
  | { type: "mermaid",       content: string }
  | { type: "calculator",    content: CalculatorArtifactPayload }
  | { type: "configurator",  content: ConfiguratorArtifactPayload }
  | { type: "card",          content: CardArtifactPayload }
  | { type: "text",          content: string }
```

`ArtifactRouter` becomes a pure `switch (artifact.type)` — no `JSON.parse`, no fallback branch. `ReactArtifact.tsx` (the `<iframe>` JSX eval) is deleted: every typed case already has a safe renderer.

Exit criterion: `grep JSON.parse web/components/artifacts/` returns nothing. Calculator / configurator / card artifacts render from typed objects only.

---

## 7. Unified Citation model

Today:

- `QueryMatch` — full retrieval shape (score, text, chunk_type, image_path, asset_id).
- `Source` — lightweight projection used by `AnswerBlock`.
- `Citation` (backend) — `{page, section, chunk_id, source_tool}`.

The frontend has been working around the impedance mismatch.

**Change.** Adopt the backend's `Citation` shape as the frontend's single source of truth.

```ts
type Citation = {
  page: number;
  section: string;
  chunk_id?: string | null;
  source_tool: string;
  image_path?: string | null;
  excerpt?: string;
  source_region?: { x: number; y: number; w: number; h: number } | null;
};
```

Every component consumes `Citation[]`. `QueryMatch` remains as a backend-only fetch DTO but is mapped into `Citation[]` inside `lib/api/sessions.ts` before entering components / stores.

Click semantics: every `[1]` marker in `answer_text` resolves to `entry.citations[0]`. Clicking the marker:

1. Highlights the matching `SourceCard` in the right rail.
2. Scrolls the rail (or opens the mobile `Sheet`) into view.
3. Opens `PageViewer` with the cited page + optional bbox.

Exit criterion: the word `QueryMatch` doesn't appear in any component file (only in `lib/api/sessions.ts`).

---

## 8. Trust UX — wire the built-but-idle components

### 8.1 `AnswerBlock` layout after refactor (desktop)

```
┌─ AnswerBlock ────────────────────────────────────────────────┐
│  ◉  At 200 A on 240 VAC, the MIG duty cycle is 25%[1].   ▸  │
│                                                              │
│  ▾ Thinking trail (toggleable)                               │
│  duty_cycle → calculator · 2 tools · 1 chunks / 1 hits ·     │
│  accept ...                                                  │
│                                                              │
│  ┌─ Artifact ─────────────────────────────────────────┐     │
│  │ Rated duty cycle · Vulcan OmniPro 220               │     │
│  │ ...                                                 │     │
│  └─────────────────────────────────────────────────────┘     │
│                                                              │
│  [Confidence: high ●]                         👍  👎         │
└──────────────────────────────────────────────────────────────┘
```

### 8.2 Mount map (by entry.status)

| Status | What renders inside `AnswerBlock` |
|---|---|
| `pending` | `AnswerSkeleton` (§19) |
| `planning` | `AnswerSkeleton` + `ThinkingChips` (empty) |
| `retrieving` | `AnswerSkeleton` + `ThinkingChips` (populated) |
| `streaming` | `TokenStream` + growing `ThinkingChips` |
| `done` | Answer markdown + `ConfidenceBadge` + `ThinkingTrail` + `FeedbackButtons` + optional `Artifact` |
| `clarification` | `ClarificationCard` replaces the answer body |
| `blocked` | `BlockBanner` + safety-only response markdown (verbatim) |
| `error` | `ErrorBlock` (§18) with retry |

The mapping is exhaustive — no state is unhandled.

### 8.3 Wiring the feedback flow

`FeedbackButtons` already POSTs `/api/failure-reports`. The `query_id` prop comes from `entry.queryId` (captured by the reducer's `done` event).

Exit criterion: every answer ships with confidence badge, thinking-trail toggle, and feedback buttons. Clarifications, blocks, and errors replace the answer body in place. None of this is behind a flag — it's the default.

---

## 9. Runtime validation at the boundaries

Two boundaries today have no validation: the SSE parse and the REST fetch.

**SSE boundary.** Add `lib/events.ts` with a Zod schema per `AgentEventType`. The `use-agent-stream` hook runs each parsed frame through `AgentEventSchema.safeParse(frame)` before handing it to the reducer. Failures land in `entry.parse_errors[]` (surfaced in the thinking trail for debugging) rather than crashing the stream.

**REST boundary.** `lib/api/sessions.ts` gets Zod schemas for every response DTO. Failures log a diagnostic and fall back to `null`/`[]` so an API shape change doesn't wipe the UI.

Exit criterion: any malformed SSE frame or DTO is logged with a schema error; no runtime crash.

---

## 10. `PageViewer` — the citation-click destination

Backend already captures `source_region` (§5.2 of `agent-refactor-plan.md`). Frontend just needs a renderer.

**Design.**

- Component: `web/components/sources/PageViewer.tsx`.
- Props: `{ documentId, page, region?: {x,y,w,h} | null, onClose }`.
- Uses the existing `/api/assets/documents/{id}/images/page_NNN_screenshot.png` endpoint.
- Renders the PNG in a `<canvas>` so the bbox rectangle is drawn on top.
- Supports pan + zoom via CSS transform (no new deps).
- Modal overlay via the existing Radix `<Dialog>` on desktop; full-screen `<Sheet>` on mobile (§20).

Exit criterion: clicking any citation in `AnswerBlock` opens `PageViewer` on the correct page with the bbox drawn when `source_region` is present.

---

## 11. Legacy cleanup

Once §5–§10 land, the following files should disappear:

| File | Reason |
|---|---|
| `hooks/use-query-stream.ts` | Dual stream retired |
| `components/artifacts/ReactArtifact.tsx` | No untyped JSX content remains |
| `lib/types.ts :: Artifact` (legacy string-content) | Replaced by `AgentArtifact` |
| `lib/types.ts :: Source` | Replaced by `Citation` |
| `components/conversation/SourcesToggle.tsx` | Source rail always visible |

Plus the one backend change: `app/routers/sessions.py` — the `POST /{id}/query/stream` legacy endpoint can be deleted the same week the frontend hook goes. Mark it deprecated in Phase 3; remove in Phase 7.

Exit criterion: `rg use-query-stream web/` returns nothing. `rg 'interface Artifact[^A-Za-z]' web/` returns nothing.

---

## 12. Migration phases

Seven phases, each independently shippable behind a feature flag.

### Phase 1 — Types + validation (contracts first)

- Add Zod dep + `lib/events.ts` + DTO schemas.
- Add `lib/tokens.ts` + Tailwind extend (§21 prep).
- Extend `lib/types.ts` with `Citation`, `AgentArtifact` union, `ConversationEntry`, entry `status` union.
- No UI changes; no behavior changes.
- Tests: schema round-trip tests for every event type + DTO.

Exit: types package compiles; all existing tests green; schema check runs silently on every SSE frame.

### Phase 2 — Reducer + single stream

- Create `store/conversation-reducer.ts` with the full status machine (§5.3).
- Rewrite `store/conversation.ts` to hold event logs and derive view via the reducer.
- `ConversationView` mounts `use-agent-stream` + the reducer.
- Gate behind `NEXT_PUBLIC_AGENT_STREAM_ENABLED=1`. Legacy path still selectable.
- Add `ConversationEntry` to the history hydration so loaded entries also go through the reducer.

Exit: flag-enabled users run the orchestrator path exclusively; reducer coverage ≥ 95%.

### Phase 3 — Trust UX + loading + error states as default

- Rewrite `AnswerBlock.tsx` per §8 with the full status → component mapping.
- Mount `ConfidenceBadge`, `ThinkingTrail`, `FeedbackButtons`, `ClarificationCard`, `BlockBanner`.
- Ship the three loading components (`AnswerSkeleton`, `ThinkingChips`, `TokenStream`) — §19.
- Ship `ErrorBlock` + retry plumbing in `use-agent-stream` — §18.
- Wire `ClarificationCard.onChoose` → `InputBar.appendFragment`.
- Extend `store/ui.ts` with `thinkingTrailOpen`.
- Delete `use-query-stream.ts`. Flag flips on by default.

Exit: every answer ships with confidence + trail + feedback. No status shows a bare spinner. Error retries work end-to-end.

### Phase 4 — Typed artifacts + Citation model

- Drop the JSON-stringify step from `app/routers/sessions.py` (small backend change).
- Simplify `ArtifactRouter.tsx` (switch on `type`, no JSON parse).
- Retype `CardArtifact.tsx`.
- Delete `ReactArtifact.tsx`.
- Promote `Citation` in `lib/types.ts`; retype `SourcePanel` + `SourceCard`.
- Add the `[1]` marker parser in `lib/citations.ts` + wire into `AnswerBlock`.

Exit: `JSON.parse` count in `web/components/` is zero. `QueryMatch` is confined to `lib/api/sessions.ts`. Citation click → SourceCard scroll works on the eval-dataset golden questions.

### Phase 5 — PageViewer + SourceRail + middleware redirect

- `middleware.ts` resolves the session at edge; `app/page.tsx` becomes fallback-only.
- `components/sources/PageViewer.tsx` ships with bbox rendering.
- `components/sources/SourceRail.tsx` wraps `SourcePanel` (desktop rail, mobile `Sheet` stub).
- Citation click → PageViewer wiring.
- `SourcesToggle` → `SourceRail` replacement lands.

Exit: route flicker gone in a clean-cookie browser test; PageViewer opens with the bbox rectangle from `source_region`.

### Phase 6 — First-screen + mobile polish

- Rewrite `EmptyState.tsx` with welding-domain suggested prompts (§17).
- Add `lib/prompts.ts` and seed it from the eval dataset.
- Responsive breakpoints (§20): `SessionSidebar` becomes a `Drawer` below md; `SourceRail` renders as `Sheet` below lg; artifacts go full-width below md.
- `InputBar` mobile handling — full-width + sticky.
- `PageViewer` full-screen `Sheet` variant.
- Audit every touched component against `lib/tokens.ts` (§21). Replace arbitrary `p-*` / `text-*` / `rounded-*` with token references.

Exit: empty state shows 6 curated prompts; Playwright iPhone SE viewport smoke passes; `rg 'p-[0-9]'` / `rg 'text-\[' web/components/` returns only token-derived classes.

### Phase 7 — Legacy deletion

- Delete `POST /{id}/query/stream` on the backend.
- Delete `ReactArtifact.tsx`, legacy `Artifact` type, `Source` type, `SourcesToggle`.
- Remove the `NEXT_PUBLIC_AGENT_STREAM_ENABLED` flag — it's always on.
- Golden-frame test suite is the primary integration test.

Exit: `rg '"use-query-stream"' web/` empty. `rg '/query/stream"' web/` empty. The Phase-3 handoff "defer deletion" item is resolved.

---

## 13. Testing strategy

### 13.1 Per-phase test tiers

| Tier | What it covers | When it runs |
|---|---|---|
| **Zod round-trip** | Every event + DTO schema parses a recorded fixture | Every commit |
| **Reducer unit** | One test per event → entry transition, one per status-machine arrow | Every commit |
| **Component render** | Jest + testing-library smoke tests for every touched component | Every commit |
| **Hook integration** | `use-agent-stream` + reducer + MSW-mocked SSE + retry path | Every commit |
| **Golden-frame replay** | Record 20 event streams from the backend eval run; replay each through the reducer and snapshot the final `ConversationEntry` | Every commit |
| **Playwright E2E — desktop** | 5 canonical flows: happy query, clarification, redo, block, feedback submit | Pre-merge |
| **Playwright E2E — mobile (iPhone SE + Pixel 5 viewports)** | Sidebar drawer, source sheet, artifact full-width, input sticky | Pre-merge |
| **Visual-regression (Playwright screenshots)** | Each mount-map state in light + dark, desktop + mobile (16 shots per component) | Nightly |
| **Accessibility** | axe-core on each page: empty state, active thread, error block, clarification | Pre-merge |

### 13.2 Fixtures

Every event stream recorded from `python -m eval.phase5_runner --mode live --json` is checked into `web/tests/fixtures/streams/`. The golden-frame tier iterates them so any reducer change shows up as a snapshot diff.

### 13.3 Coverage gates

- **Reducer**: ≥ 95%.
- **Event Zod schemas**: every `AgentEventType` has ≥ 1 positive + 1 negative fixture.
- **Component render**: every touched component has render-and-matches-aria-tree test. No snapshot matchers.
- **Mobile viewport tests**: every phase that touches layout has a Playwright test pinned to `iPhone SE` + `Pixel 5` viewports.
- **PR gate**: no more than 2% drop on any Jest coverage number; Playwright green on desktop + mobile.

---

## 14. Risks & rollback

| Risk | Mitigation |
|---|---|
| Deleting `use-query-stream` strands users mid-stream | Dual-path ships behind `NEXT_PUBLIC_AGENT_STREAM_ENABLED` in Phase 2; legacy stays until Phase 3 flips default-on |
| Backend removes `/query/stream` before frontend catches up | Backend deletion is Phase 7, after `rg use-query-stream web/` is clean |
| Zod bundle-size cost | Zod is ~20 KB; the events schema adds ~1 KB per event type. Acceptable. |
| Artifact payload wire-format change breaks old browser tabs | Versioned: the backend keeps emitting stringified `content` until Phase 4 ships and the shim flag flips |
| Reducer bug loses a token | Golden-frame tests catch regressions on the 20 fixture streams before merge |
| Middleware redirect breaks SSR on hosts without cookie forwarding | Fallback to client-side useEffect preserved for the cookieless case |
| Dark-mode regressions after token migration | Visual-regression tier snapshots dark + light for every mount-map state |
| Mobile layout breakage | Playwright iPhone SE + Pixel 5 viewports gate PRs |
| Design-token migration feels like a rewrite | Tokens ship in Phase 1 (types only); components adopt incrementally; legacy classes keep working until Phase 6 audit |

Each phase toggles behind its own flag, so each can be reverted by a config change — no revert commits needed.

---

## 15. Final layout (post-Phase 7)

```
web/
  middleware.ts                        ← new: edge redirect
  tailwind.config.ts                   ← extends from lib/tokens.ts
  app/
    layout.tsx
    page.tsx                           ← fallback-only
    sessions/
      layout.tsx
      [id]/page.tsx
      new/page.tsx
  components/
    conversation/
      ConversationView.tsx
      ConversationThread.tsx
      MessageGroup.tsx
      QuestionBubble.tsx
      AnswerBlock.tsx                  ← rewritten: status-machine host
      InputBar.tsx                     ← extended: appendFragment + mobile
      ThreadSkeleton.tsx
      EmptyState.tsx                   ← rewritten: suggested prompts
      AnswerSkeleton.tsx               ← new: pre-first-token
      ThinkingChips.tsx                ← new: live tool chips
      ConfidenceBadge.tsx
      ThinkingTrail.tsx
      FeedbackButtons.tsx
      BlockBanner.tsx                  ← new
      RedoIndicator.tsx                ← new
      ErrorBlock.tsx                   ← new
    artifacts/
      ArtifactRouter.tsx               ← simplified: typed switch
      MermaidArtifact.tsx
      CalculatorArtifact.tsx
      ConfiguratorArtifact.tsx
      CardArtifact.tsx                 ← retyped
      ImageArtifact.tsx
      ClarificationCard.tsx
      (ReactArtifact.tsx — DELETED)
    sources/
      SourceRail.tsx                   ← new: always-visible drawer
      SourcePanel.tsx                  ← consumes Citation[]
      SourceCard.tsx                   ← consumes Citation
      PageViewer.tsx                   ← new: bbox highlighting
    shell/
      Header.tsx
      SessionSidebar.tsx               ← Drawer on mobile
      HistoryView.tsx
    ui/
      (shadcn primitives — unchanged; +Drawer, +Sheet)
    workspace/
      (document upload chrome — unchanged)
  hooks/
    use-agent-stream.ts                ← sole stream hook (+ retry)
    use-pipeline-stream.ts
    use-session.ts
    use-sessions.ts
    use-session-queries.ts
    use-health.ts
    use-breakpoint.ts                  ← new: responsive helper
    (use-query-stream.ts — DELETED)
  lib/
    types.ts                           ← Citation, ConversationEntry, AgentArtifact
    events.ts                          ← new: Zod schemas
    citations.ts                       ← new: [N] marker parser
    tokens.ts                          ← new: design tokens
    prompts.ts                         ← new: suggested-prompt list
    api.ts
    api/
      sessions.ts
      documents.ts
      failure-reports.ts               ← new thin wrapper
    env.ts
    swr-config.tsx
    session-name.ts
    utils.ts
  store/
    conversation.ts                    ← event-log backed
    conversation-reducer.ts            ← new
    session.ts
    documents.ts
    ui.ts                              ← thinkingTrailOpen, rightRailCollapsed, sidebarOpen
  tests/
    fixtures/streams/*.json            ← recorded event streams
    integration/*.test.tsx
    visual/*.spec.ts                   ← Playwright visual regressions
```

---

## 16. The key rule (mirrors the backend)

> Build the UI from a **validated, typed event stream** rendered by a **pure reducer** that any test or replay tool can run. Every trust-UX surface — confidence, thinking trail, citations, clarifications, feedback — is a first-class component of that stream, not a bolt-on. Every edge-UX surface — empty, loading, error, mobile — is a first-class branch of the entry status machine, not an afterthought.

Every section in this plan exists to enforce that rule on the frontend.

---

## 17. First-screen UX

A user who lands on `/sessions/new` without a preloaded question sees `EmptyState`. Today that component is a blank rectangle. The refactor replaces it with a welding-domain onboarding surface.

### 17.1 Layout

```
┌─ EmptyState (centered, max-w-2xl) ──────────────────────────────┐
│                                                                 │
│                      ◉ Prox                                     │
│      Ask about welding setup or troubleshooting                │
│                                                                 │
│                                                                 │
│  Try one of these:                                             │
│                                                                 │
│  ┌──────────────────────┐  ┌──────────────────────┐           │
│  │ ⚙  Settings for MIG  │  │ 🔧 Why is my weld    │           │
│  │   on 3/16 steel      │  │   porous?            │           │
│  └──────────────────────┘  └──────────────────────┘           │
│                                                                 │
│  ┌──────────────────────┐  ┌──────────────────────┐           │
│  │ ⚡ Duty cycle at     │  │ 🛡  What PPE is      │           │
│  │   200 A on 240 VAC   │  │   required?          │           │
│  └──────────────────────┘  └──────────────────────┘           │
│                                                                 │
│  ┌──────────────────────┐  ┌──────────────────────┐           │
│  │ 📐 Polarity for      │  │ 🔥 My wire keeps     │           │
│  │   flux-cored welding │  │   birdnesting        │           │
│  └──────────────────────┘  └──────────────────────┘           │
│                                                                 │
│        ▸ All six map to a different intent — at least one     │
│          hits every skill (setup / troubleshooting / duty /   │
│          safety / polarity / wire-feed)                       │
└─────────────────────────────────────────────────────────────────┘
```

### 17.2 Suggested prompts (seed list)

Lives in `lib/prompts.ts` — one curated list per skill, shuffled deterministically per session ID so returning users see the same prompts. The six surfaced on empty state are one per skill to demonstrate breadth:

| Skill | Prompt |
|---|---|
| `setup` | "Settings for MIG on 3/16 mild steel" |
| `troubleshooting` | "Why is my weld porous?" |
| `duty_cycle` | "What's the MIG duty cycle at 200 A on 240 VAC?" |
| `safety` | "What PPE is required for welding?" |
| `setup` (polarity) | "What polarity for flux-cored welding?" |
| `troubleshooting` (wire feed) | "My wire keeps birdnesting" |

Editing the list is a PR to `lib/prompts.ts`. The CI Zod-round-trip tier includes a test that every prompt routes to a non-`general` intent via the rule-first classifier (ensures the onboarding demonstrates intent coverage).

### 17.3 Behaviour

- Clicking a prompt card populates `InputBar` and submits — same code path as typing manually.
- The empty state also shows on any session whose thread is empty (e.g. a freshly opened past session with no queries), so returning users who cleared history also see hints.
- Onboarding micro-hints under each prompt in small text: "Needs MIG/TIG/Stick and thickness" for ambiguous examples.
- Accessibility: prompt cards are `<button>` elements with `aria-label` including the full prompt text.

Files touched: `components/conversation/EmptyState.tsx` (rewrite), `lib/prompts.ts` (new), `hooks/use-agent-stream.ts` (expose a way to seed the input without sending).

Exit criterion: empty state shows 6 prompts; clicking one auto-sends; Playwright test verifies each prompt routes through the same code path and produces a non-clarification response in mock mode.

---

## 18. Error UX

### 18.1 What can fail

| Failure | How it surfaces |
|---|---|
| SSE stream drops mid-turn | hook receives a raw `error` event → reducer → `entry.status = "error"` |
| HTTP 5xx from the backend | fetch wrapper in `lib/api/sessions.ts` returns a typed error; hook emits a synthetic `error` event |
| Zod validation on a frame | reducer adds to `entry.parse_errors[]`; when ≥ 3 frames fail in a single stream, hook emits a synthetic `error` event |
| Orchestrator catches an uncaught exception | backend emits `{type: "error", payload: {message}}` → reducer |
| Network offline | fetch wrapper rejects → hook emits `{retryable: true}` |
| Backend deploy mid-stream | 5xx on subsequent frames → synthesised `error` with `retryable: true` |

### 18.2 `ErrorBlock` component

```
┌─ ErrorBlock (red-tinted card, rounded-md, p-4) ────────────────┐
│  ⚠  Something went wrong                                       │
│  The answer didn't finish streaming. The thinking trail below │
│  shows how far we got.                                         │
│                                                                │
│  [ Try again ]  [ Report issue ]                               │
│                                                                │
│  ▾ Thinking trail   (same toggle as the happy path)            │
└────────────────────────────────────────────────────────────────┘
```

Props: `{ entry: ConversationEntry, onRetry: () => void, onReport: () => void }`.

Content rules:

- Headline is always friendly and non-scary. No stack traces, no HTTP codes user-side.
- Sub-copy names what happened in plain language — "The answer didn't finish streaming", "We couldn't reach the server", "The response wasn't valid".
- **Try again** re-runs the same question via `use-agent-stream.retry(entryId)`. Button is hidden when `entry.status === "error" && entry.error.retryable === false`.
- **Report issue** opens the same `FeedbackButtons` modal pre-filled with the question + reason = `"other"`.
- Thinking trail is always available so the user can see how far the pipeline got before failing. This is especially useful when the Verifier BLOCK'd or a tool raised.

### 18.3 Partial-failure handling

When the stream fails mid-way but produced a partial answer, the reducer keeps `entry.answer` populated; `ErrorBlock` renders beneath it with a "This answer is incomplete" banner. Users see what was streamed, plus the retry option. The `ThinkingTrail` highlights the last successful event so a developer can tell where the failure occurred.

### 18.4 Retry semantics

- Retry replaces the failed entry in place (preserves the question + message ordering).
- Retry attempts are capped at 2 per entry; after that the **Try again** button is disabled and the user is nudged to Report.
- Each retry re-sends the same question to a fresh SSE connection — no `retry_count` header is passed to the backend (the backend doesn't care).
- Retry preserves `query_id` across attempts only if the first attempt emitted a `done` event (it wouldn't have, in the error path) — so retries always create a new row in `session_queries`.

Files touched: `components/conversation/ErrorBlock.tsx` (new), `hooks/use-agent-stream.ts` (extend with `retry`), `store/conversation-reducer.ts` (handle `error` + `retryable` flag), `components/conversation/AnswerBlock.tsx` (dispatch on `entry.status === "error"`).

Exit criterion: every failure mode above renders `ErrorBlock` (no bare spinner, no crashed page). Playwright tests assert that a forced 500 from MSW causes the error UI + functional retry.

---

## 19. Loading states

The entry status machine (§5.3) collapses "loading" into four sub-states. Each has a visible component variant.

### 19.1 Status → visual

| Status | Duration (typical) | What renders |
|---|---|---|
| `pending` | 0 – 50 ms | `AnswerSkeleton` (three shimmer rows) |
| `planning` | 50 – 300 ms | `AnswerSkeleton` + `ThinkingChips` (empty, pulsing dot) |
| `retrieving` | 300 – 700 ms | `AnswerSkeleton` + `ThinkingChips` (chips animate in as `tool_start` fires) |
| `streaming` | 700 ms – 2 s | `TokenStream` markdown renderer + `ThinkingChips` static |

### 19.2 `AnswerSkeleton`

```
┌───────────────────────────────────────────┐
│ ░░░░░░░░░░░░░░░░░░░░░░░                   │
│ ░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░            │
│ ░░░░░░░░░░░░░░░░░░░░                      │
└───────────────────────────────────────────┘
```

Three shimmer rows at varying widths (70%, 90%, 60%) with a 1.2s Tailwind `animate-pulse` on a `bg-muted` base. Plain CSS — no new deps.

### 19.3 `ThinkingChips`

```
🔎 retrieve_chunks  ⚙ run_calculator
```

One chip per `tool_start` event. Chip turns grey (muted) on `tool_end`. If a tool takes > 1 s, an inline spinner appears inside the chip. When `evidence` arrives, a trailing chip shows `📑 2 chunks · 1 hit`. After `verdict`, a final chip shows `✓ grounded` / `⚠ verifier: redo` etc.

These chips are the same visual vocabulary as `ThinkingTrail` (§8) — users see the same tool names in both surfaces, so the mental model transfers.

### 19.4 `TokenStream`

The actual answer text as it streams. We keep the existing `react-markdown` + `remark-gfm` pipeline but add:

- A blinking caret at the tail of the last rendered line while `entry.status === "streaming"`.
- Auto-scroll that pauses when the user scrolls up (already implemented in `ConversationThread` — don't regress it).

### 19.5 Prevent layout shift

All four states occupy the same minimum height (`min-h-[96px]`) so the viewport doesn't jump when the first token arrives. Same width. `AnswerBlock` owns the container; the child swaps based on status.

Files touched: `components/conversation/AnswerSkeleton.tsx` (new), `components/conversation/ThinkingChips.tsx` (new), `components/conversation/AnswerBlock.tsx` (dispatch on status).

Exit criterion: zero cumulative layout shift (CLS) measured by Lighthouse on a typical turn; every sub-state has a visual-regression snapshot.

---

## 20. Mobile behavior

### 20.1 Breakpoints

The app targets three breakpoints (Tailwind defaults):

| Breakpoint | Width | Device class |
|---|---|---|
| default  | < 640 px  | phone |
| `md:`    | ≥ 768 px  | tablet |
| `lg:`    | ≥ 1024 px | desktop |

### 20.2 Layout rules

| Region | Phone (< 768 px) | Tablet (≥ 768 px) | Desktop (≥ 1024 px) |
|---|---|---|---|
| `SessionSidebar` | Collapsed to a hamburger; opens as a `<Drawer>` that slides in from the left | Collapsible rail (icon-only) | Always-visible 240 px rail |
| `ConversationThread` | Full width | Full width minus sidebar rail | Centered (`max-w-3xl`) with room for the source rail |
| `SourceRail` (was `SourcesToggle`) | Hidden by default; opens as a full-height `<Sheet>` that slides in from the right when the user taps a citation | Icon button; opens as a `<Sheet>` | Always-visible 320 px rail |
| `AnswerBlock` artifacts | Full-width, below the answer text | Full-width | Full-width inside the thread column |
| `InputBar` | Sticky at the bottom, full-width, 56 px tall (finger target) | Sticky, same height | Sticky, max-w matches thread |
| `PageViewer` | Full-screen `<Sheet>`, bottom-sheet variant | Standard `<Dialog>` | Standard `<Dialog>` |
| `ClarificationCard` | Quick-reply chips wrap to 2 rows | Single row | Single row |
| `ThinkingTrail` | Stays collapsed by default on phones to save vertical space | Toggleable | Toggleable |

### 20.3 `use-breakpoint` hook

Trivial wrapper around `window.matchMedia` that returns `"phone" | "tablet" | "desktop"` and re-renders on resize. Used by components that must choose between `<Dialog>` and `<Sheet>` at runtime (primarily `PageViewer`).

### 20.4 Touch targets

- Every interactive element is ≥ 44 × 44 px tappable area on phone.
- Citation superscripts get an `inline-block` 4-px padding so they're tappable.
- Source cards have a ≥ 44-px tall click target.

### 20.5 Scroll discipline

On phone the thread is always the only scrollable region. Sidebar + source sheet are modal — they prevent body scroll while open. Radix's `<Drawer>` / `<Sheet>` handle this automatically.

Files touched: `components/shell/SessionSidebar.tsx` (add Drawer variant), `components/sources/SourceRail.tsx` (new), `components/sources/PageViewer.tsx` (Sheet branch), `components/artifacts/*` (full-width audit), `hooks/use-breakpoint.ts` (new), `components/ui/Drawer.tsx` + `Sheet.tsx` (shadcn primitives to add if not already present).

Exit criterion: Playwright green on iPhone SE (375 × 667) and Pixel 5 (393 × 851) viewports across all 5 canonical flows. No horizontal scroll on phone. No touch target smaller than 44 × 44 px (enforced by an axe rule).

---

## 21. Design system consistency

### 21.1 Token module

`lib/tokens.ts` exports the full set. Tailwind's `tailwind.config.ts` extends from it so utility classes (`p-2`, `text-sm`, etc.) resolve to the same values the tokens define. No component hand-picks a pixel value.

### 21.2 Spacing scale

| Token | Value | Tailwind class | Typical use |
|---|---|---|---|
| `space.0`  | 0   | `p-0`    | no padding |
| `space.1`  | 4   | `p-1`    | chip padding |
| `space.2`  | 8   | `p-2`    | icon button |
| `space.3`  | 12  | `p-3`    | inline card |
| `space.4`  | 16  | `p-4`    | default card |
| `space.6`  | 24  | `p-6`    | section separator |
| `space.8`  | 32  | `p-8`    | page-level |

Components MUST use `space.*` values exclusively. `p-2.5`, `p-5`, arbitrary `p-[14px]` are CI-rejected by a grep rule.

### 21.3 Typography scale

| Token | Size / Line height | Tailwind class | Typical use |
|---|---|---|---|
| `text.xs`   | 12 / 16  | `text-xs`   | chip labels, trail rows |
| `text.sm`   | 14 / 20  | `text-sm`   | body, card dt/dd |
| `text.base` | 16 / 24  | `text-base` | answer markdown |
| `text.lg`   | 18 / 28  | `text-lg`   | section header |
| `text.xl`   | 20 / 28  | `text-xl`   | empty-state headline |
| `text.2xl`  | 24 / 32  | `text-2xl`  | page title |

Font weight: `400` (normal), `500` (medium — default for labels), `600` (semibold — headings). No `font-bold` (700) — it's reserved for `<strong>` inline within markdown.

### 21.4 Colour tokens (consume existing CSS vars)

The existing `globals.css` already defines `--background`, `--foreground`, `--primary`, `--muted`, `--destructive`, `--accent` using oklch. `lib/tokens.ts` exports named helpers:

| Token | Maps to CSS var | Typical use |
|---|---|---|
| `colour.fg`           | `var(--foreground)`          | body text |
| `colour.fg.muted`     | `var(--muted-foreground)`    | secondary text |
| `colour.bg`           | `var(--background)`          | page background |
| `colour.bg.card`      | `var(--card)`                | card surface |
| `colour.primary`      | `var(--primary)`             | CTAs |
| `colour.accent`       | `var(--accent)`              | chips, hovered rows |
| `colour.warning`      | `var(--warning)`             | medium-confidence, clarification |
| `colour.danger`       | `var(--destructive)`         | low-confidence, errors, block banner |
| `colour.success`      | `var(--success)`             | high-confidence, accept verdict |

Phase-5 components' hand-picked `bg-emerald-100 / amber-100 / red-100` Tailwind classes are replaced with `bg-[color:var(--success-soft)]` etc. sourced from tokens. Dark mode works automatically because the CSS vars already swap under `.dark`.

### 21.5 Radius + elevation

| Token | Value | Tailwind class |
|---|---|---|
| `radius.sm` | 4 px  | `rounded` |
| `radius.md` | 8 px  | `rounded-md` |
| `radius.lg` | 12 px | `rounded-lg` |
| `shadow.sm` | subtle border shadow | `shadow-sm` |
| `shadow.md` | card elevation | `shadow-md` (dialogs) |

Components standardise on `radius.md` for cards and `radius.lg` for modals.

### 21.6 Motion

| Token | Value | Typical use |
|---|---|---|
| `motion.fast`   | 120 ms | chip hover |
| `motion.medium` | 200 ms | card hover, drawer open |
| `motion.slow`   | 320 ms | Dialog / Sheet entry |

Tailwind `duration-*` + `ease-out` for everything. No custom keyframes beyond `animate-pulse` (skeleton) and `animate-spin` (loading dot).

### 21.7 Consumption rule + lint

A CI lint rule (simple `rg` in the pre-commit hook) rejects:

- `p-[0-9]+(?:\.5)?` arbitrary values in `className` — must resolve to a token.
- `text-\[` arbitrary sizes.
- Hard-coded hex colours in JSX.
- Inline `style={{...}}` except in `PageViewer` (canvas transform) and skeleton (animation delay).

Files touched: `lib/tokens.ts` (new), `tailwind.config.ts` (extend theme), `app/globals.css` (add missing soft-colour vars), the Phase-5 components (audit + replace hand-picked classes). The audit is a Phase-6 deliverable and affects every touched component from Phases 1–5.

Exit criterion: the CI lint passes with zero exceptions outside the named whitelist. Every touched component passes a design-consistency review against the token table.

---

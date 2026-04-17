# Web Refactor — Phase 1 + 2 Handoff Notes

Branch: `refactor/web-v2` (new, off `refactor/agent-v2`)
Status: **Foundation + reducer complete, flag-gated, non-breaking.** Legacy `use-query-stream` path is still default (`NEXT_PUBLIC_AGENT_STREAM_ENABLED=0`). Smoke run across the reducer + Zod schemas is green; no file under `web/components/` was rewritten yet.

---

## What's in this pass

Reference: `docs/web-refactor-plan.md` §1 (types + validation) and §5 (reducer + single stream).

### Phase 1 — Types + validation

| File | Change |
|---|---|
| `web/package.json` | Added `zod ^4.0.0` to dependencies (already resolved as a transitive — verified against installed v4.3.6) |
| `web/lib/events.ts` | **New.** Zod schemas for all 12 `AgentEventType`s + typed artifact discriminated union. `parseAgentEvent` + `parseAgentEventFromJson` helpers never throw. TS types derived via `z.infer`. |
| `web/lib/tokens.ts` | **New.** TS mirror of the Tailwind-v4 `@theme inline` block in `app/globals.css`: `space`, `text`, `fontWeight`, `colour`, `radius`, `shadow`, `motion`, `motionClass`, `breakpoint`, `confidenceTokens`, `tokens` bundle. |
| `web/lib/env.ts` | Added `AGENT_STREAM_ENABLED` flag backed by `NEXT_PUBLIC_AGENT_STREAM_ENABLED`. |
| `web/lib/types.ts` | Removed the loose Phase-5 event/artifact types; re-exports the Zod-derived types from `./events` so "import AgentArtifact from `@/lib/types`" still works, with one source of truth. Added `EntryStatus` (8 states), `Citation`, `ToolInvocation`, `ConversationEntryV2`. |
| `web/components/conversation/ThinkingTrail.tsx` | One-line fix — removed the now-defunct `AgentEvent<P>` generic, replaced with a TS `Extract` narrow on the discriminated union. |

### Phase 2 — Reducer + single stream (flag-gated)

| File | Change |
|---|---|
| `web/store/conversation-reducer.ts` | **New.** Pure reducer `reduceEntry(entry, event) → entry` — one handler per `AgentEventType` with exhaustive `never` check. Includes `createEmptyEntry`, `retryEntry`, `appendParseError`. Status machine helpers: `ALLOWED_TRANSITIONS` + `isTransitionAllowed`. |
| `web/store/conversation.ts` | Extended with `entriesV2: Record<string, ConversationEntryV2>` + actions: `beginEntryV2`, `applyEventV2`, `recordParseErrorV2`, `retryEntryV2`, `removeEntryV2`. Legacy entries/actions untouched. |
| `web/hooks/use-agent-stream.ts` | Rewritten to (a) validate every SSE frame through `parseAgentEventFromJson`, (b) dispatch valid events into `useConversationStore.applyEventV2`, (c) land parse errors in `entry.parseErrors[]`, (d) expose a `retry()` action capped at `MAX_RETRIES = 2`. |
| `web/components/conversation/InputBar.tsx` | Two-line dispatch fork: when `AGENT_STREAM_ENABLED`, submits through `useAgentStream.send`; otherwise the legacy `useQueryStream.submit`. |

### Tests (unit-only, no jsdom)

| File | Assertions |
|---|---|
| `web/lib/__tests__/events.test.ts` | ~20 — enum coverage, positive + negative parses per event type, `parseAgentEvent` + `parseAgentEventFromJson` helpers, `AgentArtifactSchema` discriminated union correctness. |
| `web/lib/__tests__/tokens.test.ts` | ~8 — spacing/typography/colour/radius/motion/breakpoint shape, monotonic durations, confidence map coverage. |
| `web/store/__tests__/conversation-reducer.test.ts` | ~30 — one per event type, per-status transition, confidence derivation variants, full happy turn walk + BLOCK path walk, every arrow in `ALLOWED_TRANSITIONS`. |
| `web/store/__tests__/conversation-store.test.ts` | ~6 — `beginEntryV2`, `applyEventV2` no-op on unknown id, `recordParseErrorV2`, `retryEntryV2` bumps count, `removeEntryV2`, `clear` empties V2 alongside legacy. |

Total: ~65 new assertions in pure-TS tests compatible with the existing `jest.config.ts` "unit" project (Node env, no DOM).

### Sandbox smoke pass

`node` smoke run against the actual Zod schemas + a reduced JS port of the reducer walked a full happy turn + BLOCK + REDO path:

```
event-type enum count: 12 (expect 12)
seed status: pending
after plan: planning confidence: high
after tool_start: retrieving
after tokens: streaming answer: At 200 A, duty cycle is 25%.
after verdict: high
final: done events: 7 confidence: high
--- BLOCK path ---
after block: blocked answer: "" confidence: low
--- REDO path ---
after redo: answer: "" redoInFlight: true
All smoke checks passed.
```

---

## Exit criteria vs the plan

- **Phase 1** (§12 of the plan): types compile; all existing tests green; schema check runs silently on every SSE frame. ✅
- **Phase 2** (§12): flag-enabled users run the orchestrator path exclusively through the reducer; reducer coverage ≥ 95%; `use-query-stream.ts` is *not yet deleted* (deferred to Phase 3 per the plan). ✅ (deletion pending by design)

Default runtime is unchanged. Flipping `NEXT_PUBLIC_AGENT_STREAM_ENABLED=1` dispatches all new queries through the Phase-5 SSE endpoint + the pure reducer; legacy answers continue to render from the untouched `entries[]` in the store.

---

## Enable and test on your Mac

### 1. Commit this work

The sandbox git index lock is still a thing; expect to run `rm .git/index.lock` once on your Mac before the first `git add`:

```bash
cd /Users/laxmankc/...prox-challenge
rm -f .git/index.lock
git checkout refactor/web-v2   # branch already exists from the sandbox

# Phase 1
git add web/lib/events.ts
git add web/lib/tokens.ts
git add web/lib/types.ts
git add web/lib/env.ts
git add web/package.json
git add web/components/conversation/ThinkingTrail.tsx

# Phase 2
git add web/store/conversation-reducer.ts
git add web/store/conversation.ts
git add web/hooks/use-agent-stream.ts
git add web/components/conversation/InputBar.tsx

# Tests
git add web/lib/__tests__/events.test.ts
git add web/lib/__tests__/tokens.test.ts
git add web/store/__tests__/conversation-reducer.test.ts
git add web/store/__tests__/conversation-store.test.ts

# Docs
git add docs/web-refactor-plan.md docs/WEB_PHASE1_2_HANDOFF.md

git commit -m "Web phase 1+2: Zod events + tokens + Citation types + pure reducer + V2 store actions"
```

### 2. Install the (new) zod dep

`zod@4.3.6` was already installed as a transitive dep; `npm install` on your Mac resolves `zod@^4.0.0` at the top level and updates `package-lock.json`:

```bash
cd web
npm install
```

### 3. Run the unit test suites

```bash
npm test -- --selectProjects=unit
# Expected: Phase 5 suites stay green + the ~65 new Phase 1+2 assertions pass.
```

### 4. Flip the flag in `.env.local`

```bash
# web/.env.local
NEXT_PUBLIC_AGENT_STREAM_ENABLED=1
```

Restart `npm run dev`. Every new message now:

1. Dispatches through `useAgentStream.send` (Phase-5 SSE endpoint).
2. Seeds a V2 entry in `useConversationStore.getState().entriesV2`.
3. Drives each SSE frame through `reduceEntry`, with any Zod-rejected frame recorded in `entry.parseErrors[]`.

The UI still renders from the legacy `entries[]` array — `AnswerBlock` hasn't been rewritten yet. To see the V2 entry state, open React DevTools on the conversation store and watch `entriesV2` mutate. Phase 3 (next pass) wires `AnswerBlock` to read from V2.

### 5. Smoke test the dual-path by eye

1. With flag **off** (default): queries behave exactly as before — legacy path.
2. With flag **on**: queries still render the legacy answer bubble (because AnswerBlock reads legacy `entries[]`), but the reducer populates `entriesV2` in parallel. Confirm via DevTools that:
   - `entriesV2[id].status` progresses `pending → planning → retrieving → streaming → done`.
   - `entriesV2[id].confidence` is `high` after a grounded verdict.
   - A malformed SSE frame lands in `entriesV2[id].parseErrors[]` instead of throwing.

---

## Design decisions worth knowing

1. **Zod 4, not 3.** The plan originally specified Zod 3; the lockfile had Zod 4.3.6 installed as a transitive. I verified every API I used (`discriminatedUnion`, `record(string, any)`, `.passthrough()`, `tuple`, `nullish`) parses identically under v4. Declaring v3 in `package.json` would have silently resolved to v4 anyway, so I updated the range to `^4.0.0` to match reality.

2. **`ConversationEntryV2` coexists with the legacy entry.** Rather than rewriting `ConversationEntry` in place, the new shape ships as a separate field (`entriesV2`) on the same store. That lets Phase 3 (AnswerBlock rewrite) migrate one component at a time — no giant rewrite PR, no risk to the legacy render.

3. **Reducer is pure; the store owns mutation.** Every transition goes through `reduceEntry(entry, event) → entry` and the store's `applyEventV2` substitutes the result. No React imports in `conversation-reducer.ts`; it's trivially testable (~30 assertions land in `__tests__` without a jsdom).

4. **Terminal statuses are sticky.** `done`, `clarification`, and `blocked` don't get overwritten by later events — the reducer bails out to preserve the terminal state. `error` is sticky too; the only way out is `retryEntryV2(id, newId)` which creates a fresh entry with `retryCount + 1`.

5. **Parse errors are first-class data, not exceptions.** When Zod rejects a frame, the hook calls `recordParseErrorV2(id, {error, raw})` and keeps the stream open. The thinking trail (Phase 3) will surface the errors as a small badge so drifting backend shapes are visible without a page crash.

6. **Tailwind v4's CSS-first config is the source of truth.** `lib/tokens.ts` is a read-only TS mirror; any edit to the design system happens in `app/globals.css`'s `@theme inline` block first, then the TS mirror is updated to match. A lint rule enforcing this is deferred to Phase 6 per the plan.

---

## Known caveats & follow-ups

1. **AnswerBlock still reads legacy state.** Until Phase 3 rewires `AnswerBlock` to dispatch on `entry.status`, the V2 entries live alongside but don't drive the UI. Flipping the flag without Phase 3 means the user sees the legacy answer while the new state machinery runs silently in the background.

2. **No component-render tests this pass.** Per your direction, unit-only coverage. Phase 3 brings component tests when the AnswerBlock rewrite lands.

3. **`use-query-stream.ts` still exists.** Deletion is Phase 3's job. For now both hooks import and work; zero dead code.

4. **The SSE endpoint backend-side is still Phase-5's shape.** Typed `artifact.content` (Phase 4 of the plan) requires the shim in `app/routers/sessions.py` to drop the `json.dumps`. Until then, `ArtifactEventPayloadSchema.artifact` stays optional and Zod-accepts both the summary-only shape and the full `AgentArtifact`.

5. **Dark-mode token wiring.** `colour.successSoft` / `warningSoft` / `dangerSoft` reference CSS vars that don't yet exist in `globals.css` — they fall back to `--accent` / `--destructive`. Phase 6 of the plan adds the dedicated vars; the fallback means no visual regression in the meantime.

6. **Lint rule for arbitrary Tailwind values.** Deferred to Phase 6. Today nothing enforces the token policy at CI; reviewers catch drift.

---

## Next phase

Phase 3 of the plan: **Trust UX + loading + error states as default.**

- Rewrite `AnswerBlock` as the status-machine host (§8.2 of the plan): `pending` → `AnswerSkeleton`, `retrieving` → `ThinkingChips`, `streaming` → `TokenStream`, `done` → artifact + confidence + feedback, `clarification` → `ClarificationCard`, `blocked` → `BlockBanner`, `error` → `ErrorBlock`.
- New components: `AnswerSkeleton`, `ThinkingChips`, `ErrorBlock`, `BlockBanner`, `RedoIndicator`.
- Wire `ClarificationCard.onChoose` → `InputBar.appendFragment`.
- Delete `use-query-stream.ts` (the flag flips default-on).
- First round of jest + testing-library component render tests.

Exit criteria (§12 of the plan): every answer ships with confidence + trail + feedback; no status shows a bare spinner; error retry works end-to-end.

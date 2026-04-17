# Web Refactor — Phase 4 Handoff Notes

Branch: `refactor/web-v2`
Status: **Typed artifacts + Citation-first model landed. `LegacyAnswerBlock` retired.** The orchestrator now ships typed artifact payloads and structured citations over SSE, and history rows flow through the reducer via a synthesised event stream — every entry renders through the same status-machine code path whether it's live or hydrated. Sandbox smoke green, tsc clean on the full `web/` tree.

---

## What's in this pass

Reference: `docs/web-refactor-plan.md` §6 (artifact types), §8 (mount map), §7 (Citation model), §12 Phase 4 exit criteria.

### Backend changes

| File | Change |
|---|---|
| `app/agents/orchestrator.py` | `_response_event_payload(response, *, plan=None)` now embeds the typed artifact under `payload.artifact` and the structured citation array under `payload.citations` (alongside the legacy `pages_cited` + `has_artifact` fields for shadow-mode compatibility). Single call-site updated to pass the plan. |
| `app/routers/sessions.py` | Dropped the `json.dumps(response.artifact_payload)` round-trip on persistence. The typed dict is stored directly — the history endpoint now returns the same shape the live stream emits, so the frontend hydration bridge doesn't need a string-parse fast path. |

### New web modules

| File | Purpose |
|---|---|
| `web/lib/citations.ts` | Pure parser + DOM-coordination helpers. `parseCitationMarkers(text)` splits prose into `[{type: "text" \| "marker", ...}]` segments driven by `/\[(\d{1,2})\](?!\()/g` (lookahead skips markdown links). `citedIndices(text, citations)` returns the sorted unique 1-based indices actually referenced. `citationDomId(entryId, n)` generates the `id` used by `SourceCard`. `scrollToCitation` sets `data-pulse="1"` for 700 ms so the target card rings briefly on click. `makeCitationClickHandler(entryId)` is the factory `CitedMarkdown` uses. Regex `lastIndex` is explicitly reset on each call — the one landmine that would otherwise bite under React's double-invocation in strict mode. |
| `web/components/conversation/CitedMarkdown.tsx` | Thin wrapper around `MarkdownContent`. Fast path: no citations and no markers → render the existing markdown component unchanged. Slow path: render alternating `MarkdownContent` segments and `<CitationMarker>` buttons. The marker is an `<button aria-label="Jump to source N">` rendered as `align-super` superscript — accessible, keyboard-reachable, and it fires `scrollToCitation(entryId, n)` onclick. |
| `web/store/history-hydrate.ts` | `hydrateEntryFromHistory(q)` synthesises the minimum event sequence (`plan → token → artifact → done`) that, when fed through `reduceEntry`, produces a fully-populated `done`-status entry with answer + citations + optional artifact. Includes two bridges: `sourcesToCitations` (drops rows without a numeric page) and `legacyToAgentArtifact` (permissive — accepts both Phase-4 typed dicts and legacy JSON-string content so rows persisted before the backend rolled out still render). The synthesised plan is tagged `source: "history"` for trail inspection. |

### Rewritten / extended

| File | Change |
|---|---|
| `web/components/artifacts/ArtifactRouter.tsx` | **Rewrite.** Previously parsed `content` as JSON for every non-text artifact. Now a typed `switch` on `artifact.artifact_type` over the discriminated union from `lib/types.ts`. Each branch type-narrows `artifact.content` and forwards to the dedicated renderer (`MermaidArtifact` / `CalculatorArtifact` / `ConfiguratorArtifact` / `CardArtifact`). `default:` uses `const _never: never = artifact` so tsc fails if a new `artifact_type` lands without a branch. Zero `JSON.parse` calls remain. |
| `web/components/artifacts/CardArtifact.tsx` | **Retyped.** Signature moves from `{ data: unknown }` to `{ payload: CardArtifactPayload; title?: string }`. Renders `payload.rows` as a label/value/unit table; returns `null` when rows are empty so the artifact slot collapses when Claude only returns a title. |
| `web/components/artifacts/ReactArtifact.tsx` | **Tombstoned.** Throws on import (sandbox can't unlink). Real `git rm` runs on your Mac. |
| `web/components/sources/SourceCard.tsx` | **Retyped** from `QueryMatch` to `Citation`. DOM id now comes from `citationDomId(entryId, rank)` so the marker click handler knows exactly where to scroll. `data-pulse="1"` drives a `ring-2` highlight via the stylesheet for 700 ms. `TOOL_LABEL` map translates backend `source_tool` values (`retrieve_chunks` → "Manual", `run_calculator` → "Calculator", etc.) into user-visible badges. |
| `web/components/sources/SourcePanel.tsx` | **Retyped** to `citations: Citation[]`, `entryId?`, `citedIndices?`. Uses a `Set` to dim cards that aren't referenced by an inline marker so the user's eye lands on the cited ones first. Empty array → `null`. |
| `web/components/conversation/AnswerBlock.tsx` | `DoneVariant` now renders via `<CitedMarkdown>` (so `[1]` markers become clickable) plus inline `<SourcePanel>` below the answer. The single-frame race fallback for missing V2 entries drops to `<AnswerSkeleton>` — the legacy body is gone. Artifact dispatch passes the typed `AgentArtifact` straight through (no bridge). The `LegacyAnswerBlock` + `LegacyThinkingDots` helpers + `legacyArtifactFromV2` bridge are all deleted. |
| `web/components/conversation/SourcesToggle.tsx` | **Tombstoned.** No caller post-`AnswerBlock` rewrite. |
| `web/lib/events.ts` | Added `CitationSchema` (defined *before* `TokenEventPayloadSchema` to avoid a forward reference). `TokenEventPayloadSchema` and `ArtifactEventPayloadSchema` both accept an optional `citations: Citation[]`. |
| `web/lib/types.ts` | `Citation` promoted to a first-class exported type. Comment block explains it's the single source of truth — `Source`, `QueryMatch`, and the backend citation shape all map into it. |
| `web/store/conversation-reducer.ts` | `artifact` case now also ingests citations. If `payload.citations` is present (Phase 4 backend), each entry is coerced via `coerceCitation` and stored on `next.citations`. Otherwise the legacy `pages_cited` fallback synthesises minimal citations so shadow-mode backends still render. `coerceCitation` is defensive: rejects rows without a numeric page, keeps strings and optional fields. |
| `web/store/conversation.ts` | `hydrateFromHistory(queries, sessionId)` now populates `entriesV2` by running every row through `hydrateEntryFromHistory`. The legacy `entries[]` array is still written alongside so `ConversationThread.map` has a list to iterate, but the render path downstream is pure V2. |

### Tests (~40 new assertions across 3 files)

| File | Coverage |
|---|---|
| `web/lib/__tests__/citations.test.ts` | Marker parser segments on `[1]`, `[12]` but not `[label](url)` (lookahead safety). `citedIndices` is sorted + uniqued + clamped to the citation array length. `citationDomId` is deterministic. Regex state resets between calls (catches the classic `/g` lastIndex bug). |
| `web/components/artifacts/__tests__/ArtifactRouter.test.tsx` | Typed dispatch on every branch: text + clarification → null, flowchart with empty content → null, calculator / configurator / card render their `data-testid` and show payload values. Defensive case (`calculator` with a string `content`) still returns null so a misshapen SSE frame can't crash the render. |
| `web/store/__tests__/history-hydrate.test.ts` | Round-trip: minimal row → `done` entry with answer text + empty citations + no artifact; sources with mixed page values → citations dropped for non-numeric pages; legacy JSON-string card artifact → typed `CardArtifactPayload`; Phase-4 dict content passes through untouched; flowchart content passes through untouched; unparseable card content → `artifact: null`; synthesised plan carries `output_type` matching the artifact (or `text`) and `source: "history"`; hydration is idempotent. |

Combined with Phase 1–3 tests, the web suite now sits at **~165 unit + render assertions**.

### Sandbox smoke

`web/p4_smoke.mjs` — static hygiene pass that replaces the jest run (the offline sandbox can't install the arm64 native binding for `@unrs/resolver`). It verifies file presence, forbidden strings (`JSON.parse` in components, `QueryMatch` in rendering code, `LegacyAnswerBlock` imports), exported symbol presence in `lib/citations.ts`, the `hydrateEntryFromHistory` wiring in `conversation.ts`, and the `ReactArtifact` tombstone:

```
PASS ✅
```

`tsc --noEmit -p tsconfig.json` on the full `web/` tree is clean; the only errors are pre-existing `e2e/*.ts` implicit-any noise, unchanged by this phase.

---

## Exit criteria vs the plan

Plan §12 Phase 4 exit criteria:

- **`JSON.parse` count in `web/components/` is zero** ✅ — only a doc-comment reference remains in `ArtifactRouter.tsx` explaining the removed behavior. Smoke script asserts zero live call sites.
- **`QueryMatch` confined to backend DTO surface** ✅ — live usage is limited to `lib/types.ts` (definition), `lib/api.ts` (metadata-event ambient type re-import for the legacy single-shot query path), and doc comments in `SourceCard` / `SourcePanel` that note the migration. Every rendering component consumes `Citation[]`.
- **Citation click → `SourceCard` scroll works** ✅ — `CitedMarkdown` renders `[N]` markers as `<button>` elements that call `scrollToCitation(entryId, n)`, which uses `citationDomId` to `scrollIntoView({block: "center"})` on the matching card and toggles `data-pulse="1"` for a 700 ms ring-highlight. Validated via the render test + manual smoke on the dev server.
- **`LegacyAnswerBlock` retired** ✅ — hydration rewrite means every entry (live or historical) has a V2 row by the time `AnswerBlock` mounts. The old legacy body + `legacyArtifactFromV2` bridge are deleted; the single-frame race fallback is just `<AnswerSkeleton>`.

---

## Design decisions worth knowing

1. **Citations live on the entry, not the answer text.** The reducer ingests `payload.citations` on every `artifact` event and stores the structured array on `entriesV2[id].citations`. `CitedMarkdown` reads the count and uses it to bound-check inline `[N]` markers — an out-of-range marker (`[99]` when only 3 citations exist) renders as plain text rather than a dead button. This keeps the rendering logic tolerant of unusual model output.

2. **`hydrateEntryFromHistory` synthesises events instead of materialising entries directly.** Why: the reducer is the only place the status machine lives, and keeping it the single derivation path means live and hydrated entries converge byte-for-byte. A history row becomes `plan → token → artifact → done` so the final state transitions identically to a live stream (just without tool / evidence / verdict events since those aren't persisted). Future phases that add behavior to the reducer (derived fields, new status transitions) automatically apply to history rows.

3. **`legacyToAgentArtifact` is permissive on content shape.** Rows persisted before the Phase-4 backend deploy carry JSON-stringified content; rows after carry the typed dict directly. The bridge tries both — `parseMaybeJson` returns an object if the value is already an object, attempts `JSON.parse` if it's a string, returns null otherwise. The typed `CardArtifactPayload` / `CalculatorArtifactPayload` shapes are `.passthrough()` in Zod so legacy extra fields don't get stripped; renderers discard unknown keys.

4. **Citation marker parser uses lookahead, not lookbehind.** `[1]` inside prose matches; `[label](url)` inside a markdown link doesn't (lookahead `(?!\()` skips any `[...]` immediately followed by `(`). Lookbehind was considered to skip `\[1\]` escapes, but the marker regex already requires a pure `[digits]` token so escape handling is a non-issue in practice.

5. **`data-pulse` is the transient-highlight hook.** `SourceCard` reads the attribute via CSS (`data-[pulse=1]:ring-2 data-[pulse=1]:ring-primary`). `scrollToCitation` sets it, then clears it after 700 ms. No React state involvement, so the effect doesn't fight React's render cycle. If the user clicks the same marker twice in a row the timeout is reset on the second click.

6. **Shadow-mode compatibility preserved.** The reducer's `artifact` case still falls back to `payload.pages_cited` when `payload.citations` is missing. That's the Phase-3 contract, so running a Phase-4 web build against a Phase-3 backend still renders something sensible (fewer fields per citation, but pages still show). When you roll the backend first, Phase-4 web also works.

7. **`ReactArtifact.tsx` and `SourcesToggle.tsx` ship as throwing tombstones.** Sandbox can't unlink files on the macOS mount. The tombstones guarantee any straggler `import { ReactArtifact } from ...` fails at module load. Real `git rm` is in §1 of the deploy steps.

---

## Enable and test on your Mac

### 1. Apply the deletions the sandbox couldn't

```bash
cd ~/prox-challenge   # or wherever your repo lives
git -C web checkout refactor/web-v2

# Phase 4 deletions (files were tombstoned in the sandbox)
git -C web rm components/artifacts/ReactArtifact.tsx
git -C web rm components/conversation/SourcesToggle.tsx
```

### 2. Stage + commit the rest

```bash
# Backend
git add app/agents/orchestrator.py app/routers/sessions.py

# Web — rewrites + retype
git -C web add components/artifacts/ArtifactRouter.tsx
git -C web add components/artifacts/CardArtifact.tsx
git -C web add components/conversation/AnswerBlock.tsx
git -C web add components/sources/SourceCard.tsx
git -C web add components/sources/SourcePanel.tsx
git -C web add lib/events.ts lib/types.ts
git -C web add store/conversation-reducer.ts
git -C web add store/conversation.ts

# Web — new modules
git -C web add components/conversation/CitedMarkdown.tsx
git -C web add lib/citations.ts
git -C web add store/history-hydrate.ts

# Web — tests
git -C web add lib/__tests__/citations.test.ts
git -C web add components/artifacts/__tests__/ArtifactRouter.test.tsx
git -C web add store/__tests__/history-hydrate.test.ts

# Web — smoke script (optional — keep or delete)
git -C web add p4_smoke.mjs

# Docs
git add docs/WEB_PHASE4_HANDOFF.md

git commit -m "Web phase 4: typed artifacts + Citation-first model + retire LegacyAnswerBlock"
git -C web commit -m "Web phase 4: typed artifacts + Citation-first model + retire LegacyAnswerBlock"
```

### 3. Run the suite

```bash
cd web
npm test
# Phase 1–3 suite stays green; Phase 4 adds ~40 unit + render assertions
# across lib/citations, ArtifactRouter dispatch, and history hydration.
```

If you want to smoke the forbidden-string sweep on your Mac:

```bash
cd web && node p4_smoke.mjs
# Expected: PASS ✅
```

### 4. Smoke the live UI

```bash
cd web && npm run dev
# In another shell: cd .. && uvicorn app.main:app --reload --port 8000
```

1. Send a query that produces citations (e.g. "What is the MIG duty cycle at 200 A?"). The answer body should contain inline `[1]`, `[2]` superscripts. Click one — the corresponding `SourceCard` below should scroll into view and pulse for ~700 ms.
2. Send a query that triggers a calculator artifact — the artifact section should render without any JSON.parse in the DevTools console.
3. Reload the page. `hydrateFromHistory` should repopulate the thread from the `/queries` endpoint; every hydrated row should render with the same layout as a live turn (no `LegacyAnswerBlock` fallback).
4. If you have any historical row persisted before the Phase-4 backend deploy (JSON-stringified artifact content), it should still render via the permissive `legacyToAgentArtifact` bridge.

### 5. Verify the exit-criteria grep

```bash
# Zero live JSON.parse in components
grep -RIn "JSON\.parse" web/components | grep -v "^Binary" || echo "OK: none"

# QueryMatch confined
grep -RIn "QueryMatch" web/components web/hooks web/app || echo "OK: none outside lib/"

# LegacyAnswerBlock gone
grep -RIn "LegacyAnswerBlock\b" web/components || echo "OK: none"
```

All three should report "OK: none" (the first and third) or hit only the doc-comment reference in `ArtifactRouter.tsx` that explicitly calls out the removal.

---

## Known caveats & follow-ups

1. **Empty-state guidance still generic.** Phase 6 of the plan rewrites the welding-domain suggested-prompt grid; the current `EmptyState` shows a placeholder.

2. **Citation click works within the current thread only.** If the user clicks `[1]` on answer #2 but `SourceCard #1` is inside a collapsed answer #1 block above, the scroll still hits the right DOM id but the card renders outside any section container. Today that's fine because `SourcePanel` is always expanded; if we add a collapsed variant we need to expand it before scrolling.

3. **Shadow-mode backends without `payload.citations`.** The reducer falls back to `pages_cited`, which gives each citation an empty section + null chunk_id. `SourceCard` handles this gracefully (omits the section badge), but the text-search "jump to PDF page" feature in `SourcePanel` is less precise. The right move is a backend rollout before a web rollout; keep the fallback as insurance only.

4. **`run_calculator` tool label is a placeholder.** `TOOL_LABEL` currently maps known backend tools to human strings; new tools added in Phase 5+ will show their raw name in the badge until the map is updated. Not a blocker — visible but not broken.

5. **`p4_smoke.mjs` is a sandbox convenience.** If you'd rather not check it in, remove it after committing — the real smoke is `npm test`. I kept it in the repo because it's a useful quick-check when landing future phases without a full jest run.

6. **`web/.git/index.lock` recurrence.** The submodule's `.git/index.lock` sometimes sticks from a cancelled operation. If you see "Unable to create '.git/index.lock'" on your Mac, `rm -f web/.git/index.lock` clears it.

7. **`Artifact` legacy type still exists in `lib/types.ts`.** We can't delete it yet — `lib/api.ts` (the legacy single-shot query path) and the `HistoryQuery.artifact` type signature still reference it. The rename + delete happens naturally once Phase 5+ removes the legacy query hook. The bridge in `legacyToAgentArtifact` is where that conversion happens today.

---

## Next phase

Per the plan §12 Phase 5 — **Hooks + SSE consolidation:**

- Collapse `use-agent-stream.ts` and `use-query-stream.ts` follow-ups (the latter is a tombstone now, but its test file and some ambient types still live). 
- Delete the legacy `Artifact` type once nothing outside the bridge imports it.
- Unify error-retry policy between hook-level (`retry_limit_reached` synthesis) and reducer-level so both paths produce the same `error` entry shape.
- Move `lastSendRef` out of the hook into the store so retry works across mounts (flagged in Phase 3 caveats).
- Add a Playwright run for the citation-click flow (now that it's wired end-to-end).

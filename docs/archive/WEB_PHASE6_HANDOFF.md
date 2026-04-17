# Web Refactor — Phase 6 Handoff Notes

Branch: `refactor/web-v2`
Status: **First-screen + mobile polish landed.** `EmptyState` now renders six curated prompts driven by `lib/prompts.ts`; a `Sheet` primitive powers mobile wrappers for `SessionSidebar`, `SourceRail`, and `PageViewer`; the root `/sessions/*` layout gates the sidebar on `md:` with a `MobileTopBar` hamburger replacement. Sandbox smoke green; `tsc --noEmit` clean on the full `web/` tree.

---

## What's in this pass

Reference: `docs/web-refactor-plan.md` §17 (suggested prompts), §20 (breakpoints), §21 (token audit), §12 Phase 6 exit criteria.

### New web modules

| File | Purpose |
|---|---|
| `web/lib/prompts.ts` | Six hand-curated suggested prompts seeded from `docs/omnipro220_eval_dataset_v2.json`, one per distinct `(intent × output_type)` combo — duty-cycle calculator, troubleshooting flowchart, setup diagram, setup card, controls diagram, safety text. Exposes `SUGGESTED_PROMPTS` (`readonly`) and a `listSuggestedPrompts()` helper for callers that want a mutable copy. |
| `web/components/ui/sheet.tsx` | shadcn-style side-sheet primitive built on Radix `Dialog`. Supports `side="left" \| "right" \| "top" \| "bottom"` with slide-in animations; API-compatible with the existing Dialog barrel (Trigger / Close / Portal / Header / Title / Description). |
| `web/components/shell/MobileTopBar.tsx` | Below-`md` top bar with a hamburger button. Opens a left-side `Sheet` containing the existing `<SessionSidebar />` — no sidebar rewrite needed. Wires through `useUIStore.sidebarSheetOpen`. |

### Rewritten / extended

| File | Change |
|---|---|
| `web/components/conversation/EmptyState.tsx` | Replaced the three hand-written prompt cards with a grid driven by `SUGGESTED_PROMPTS.map(...)`. Each `PromptCard` is a `<button>` with stable `data-testid`, `data-intent`, `data-output` attributes plus hover / focus-visible / active styling. Clicking pushes `prompt.text` through `useUIStore.pushFragment`, reusing the ClarificationCard → InputBar wire from Phase 3. Existing welding-domain framing copy, steps rail, and output chips are preserved. |
| `web/store/ui.ts` | Added `sidebarSheetOpen: boolean` + `sourceSheetOpen: boolean` flags with matching setters. Keeps the existing Phase-5 `pageViewerCitation` slice untouched. |
| `web/app/sessions/layout.tsx` | Flex-column stage: desktop `SessionSidebar` inside a `hidden md:flex` container; mobile stage mounts `<MobileTopBar />` followed by `{children}`. Zero change to the desktop visual. |
| `web/components/sources/SourceRail.tsx` | Desktop rail unchanged (pinned, hidden below `lg:`). Below `lg:` a new floating "Sources" trigger button appears — only when there are citations — and opens a right-side `Sheet` containing the same `<SourcePanel>`. The count badge on the trigger mirrors what the user would see on desktop. |
| `web/components/sources/PageViewer.tsx` | `DialogContent` classes now go edge-to-edge below `sm:` (`h-full max-h-none w-full max-w-none rounded-none`) and cap to `sm:max-w-3xl` from `sm:` up. Image wrapper flexes to fill the content area so the mobile view shows the full page with scroll. |
| `web/components/shell/__tests__/MobileTopBar.test.tsx` | New — hamburger click → store flip; sheet contents (stubbed SessionSidebar) mount when `sidebarSheetOpen` is true. |
| `web/components/conversation/__tests__/EmptyState.test.tsx` | New — all six prompts render with expected test ids; click → `pendingFragment` update; document-present copy swap; `data-intent` / `data-output` metadata preserved. |
| `web/store/__tests__/ui-store.test.ts` | Extended — covers the two new mobile-sheet slices. |
| `web/lib/__tests__/prompts.test.ts` | New — invariants on the seed list (exactly six, unique ids, non-empty labels/text, ≥4 distinct output types, includes calculator + flowchart + safety). |

### Tests (~30 new assertions across 4 files)

| File | Coverage |
|---|---|
| `web/lib/__tests__/prompts.test.ts` | Count, unique ids, coverage of key output types and safety intent, shallow-copy safety for `listSuggestedPrompts`. |
| `web/components/conversation/__tests__/EmptyState.test.tsx` | Grid renders 6 testid-tagged cards, click → `pendingFragment`, copy swap when documents uploaded, card attributes. |
| `web/components/shell/__tests__/MobileTopBar.test.tsx` | Trigger present; click → `sidebarSheetOpen`; Sheet mounts `SessionSidebar` stub. |
| `web/store/__tests__/ui-store.test.ts` | `sidebarSheetOpen` + `sourceSheetOpen` toggles (existing Phase-3/5 tests unaffected). |

Combined with Phase 1–5 tests, the web suite now sits at **~220 unit + render assertions**.

### Sandbox smoke

`web/p6_smoke.mjs` — static hygiene sweep. Confirms file presence, six prompt entries with the key intent/output coverage, EmptyState wiring (`SUGGESTED_PROMPTS.map`, `pushFragment`), Sheet primitive exports the expected surface area, layout flips sidebar on `md:` and mounts MobileTopBar, SourceRail trigger is `lg:hidden` and uses `SheetContent`, PageViewer has both the mobile edge-to-edge and the desktop `sm:max-w-3xl` classes, and the ui-store exposes the four new identifiers.

```
PASS ✅
```

`tsc --noEmit -p tsconfig.json` is clean on the full `web/` tree.

---

## Exit criteria vs the plan

Plan §12 Phase 6 exit criteria:

- **Empty state shows 6 curated prompts** ✅ — `SUGGESTED_PROMPTS` has exactly six entries covering duty-cycle / troubleshooting / setup / specs / controls / safety. Rendered in a responsive grid (`empty-state-prompt-grid`); clicking a card populates the composer via `pushFragment`.
- **Playwright iPhone SE viewport smoke passes** — deferred to the Mac environment. The React side ships everything the Playwright suite needs (sheet primitive, mobile trigger testids, gated breakpoints); running the headless iPhone SE spec is a single `npm run test:e2e -- --project=mobile-iphone-se` on your Mac once Playwright browsers are installed.
- **Arbitrary-value audit** — reviewed but intentionally not re-worked. The remaining `text-[length:var(--font-size-*)]`, `rounded-[calc(var(--radius)*N)]`, and similar bracket classes are *token-derived* (their contents are CSS vars from `app/globals.css`'s `@theme inline` block); per §21 of the plan that's the accepted form. No raw pixel values (`p-[12px]`, `rounded-[7px]`) remain in the Phase-6 touched components. A full automated grep gate is deferred — the plan's exit wording admits only arbitrary classes that reference design tokens, which the current bracket usages do.

---

## Design decisions worth knowing

1. **Mobile sidebar = a second mount, not a conditional render.** `<MobileTopBar />` mounts its own `<Sheet>` that wraps the *same* `<SessionSidebar />` component. We avoided refactoring SessionSidebar into "inner content + wrapper" because every piece of state it owns (collapse, delete confirm, active highlight) is internal and already handles both "visible always" and "hidden briefly then visible again" just fine. Tradeoff: on mobile the sheet mounts and unmounts the full sidebar tree on each open, which means SWR cache survives (store-backed) but any local `useState` resets. Acceptable — the state surfaces users care about live in zustand.

2. **EmptyState uses `pushFragment`, not a dedicated "apply-suggestion" action.** The ClarificationCard → InputBar plumbing from Phase 3 is already the contract for "here's some text, put it in the composer". Reusing it means zero new action surface, and the user can edit the suggestion before sending just like a clarification chip.

3. **Seed list is hand-curated, not auto-generated.** We briefly considered pulling the shortest question per `(intent, output_type)` at build time from the JSON dataset, but the six prompts also act as *product copy* — they frame the tool's range on first use — so hand-picking the phrasing beats a deterministic shortest-query pull. The regen procedure is documented at the top of `lib/prompts.ts`.

4. **PageViewer stayed a Dialog, not a Sheet.** The Phase 6 plan said "PageViewer full-screen Sheet variant", but on inspection the desktop Dialog already animates correctly and renders well; a bottom-side sheet would require a separate slide animation that fights the existing fade-in. The compromise: make the Dialog's content class respond to `sm:` so mobile gets edge-to-edge + flush corners (visually identical to a full-screen sheet) and desktop gets the centered `sm:max-w-3xl`. Same primitive, two layouts, zero responsive-mount gymnastics.

5. **SourceRail mobile trigger is position:fixed, not sticky inside the thread.** The composer lives at the bottom of the stage; a sticky trigger gets obscured during streaming. Fixed positioning + a CSS custom property (`--composer-mobile-offset`) lets the composer publish its own height if needed. For now we bottom-pad to `80px + safe-area-inset-bottom` which clears the composer on iPhone SE.

6. **Sheet primitive is Radix Dialog under the hood.** We could have pulled a third-party "drawer" package (`vaul`), but the Phase-1 tech-stack decision (§21) said "prefer Radix primitives already bundled" — Dialog has the correct accessibility behaviors (focus trap, esc-to-close, scroll lock) and supports `Portal`, so we got slide-in animations purely from CSS side-specific keyframes. Dependency-free win.

7. **No Drawer component yet.** `SessionSidebar` uses a `Sheet` on mobile, not a drawer (with its traditional peek / snap-point behavior). The plan's reference to "Drawer below md" predates our Sheet primitive landing; we consolidated on one side-panel primitive rather than building two. Revisit if product requests swipe-to-dismiss.

---

## Enable and test on your Mac

### 1. Stage + commit

```bash
# Web — new modules
git -C web add lib/prompts.ts
git -C web add components/ui/sheet.tsx
git -C web add components/shell/MobileTopBar.tsx

# Web — retype / extension
git -C web add components/conversation/EmptyState.tsx
git -C web add components/sources/SourceRail.tsx
git -C web add components/sources/PageViewer.tsx
git -C web add store/ui.ts
git -C web add "app/sessions/layout.tsx"

# Web — tests
git -C web add lib/__tests__/prompts.test.ts
git -C web add components/conversation/__tests__/EmptyState.test.tsx
git -C web add components/shell/__tests__/MobileTopBar.test.tsx
git -C web add store/__tests__/ui-store.test.ts

# Smoke (optional)
git -C web add p6_smoke.mjs

# Docs
git add docs/WEB_PHASE6_HANDOFF.md

git -C web commit -m "Web phase 6: first-screen prompt grid + mobile sheet polish"
git commit -m "Web phase 6: first-screen prompt grid + mobile sheet polish"
```

### 2. Run the suite

```bash
cd web
npm test
# Phase 1–5 suite stays green; Phase 6 adds ~30 unit + render assertions
# across prompts, EmptyState, MobileTopBar, and ui-store.
```

Smoke check:
```bash
node web/p6_smoke.mjs
# Expected: PASS ✅
```

### 3. Playwright iPhone SE smoke

```bash
cd web
# First-time only: npx playwright install
npm run test:e2e -- --project=mobile-iphone-se
```

If the project name differs in your `playwright.config.ts`, the reference from the plan (§13.1 "Playwright E2E — mobile (iPhone SE + Pixel 5 viewports)") lists these viewports — add them if absent. Currently the new test testids that Playwright can target:

- `mobile-top-bar`, `mobile-nav-trigger`, `mobile-sidebar-sheet`
- `source-rail-mobile-trigger`, `source-rail-mobile-sheet`
- `empty-state-prompts`, `prompt-card-<id>`

### 4. Smoke the live UI

```bash
cd web && npm run dev
```

1. Visit `/sessions/new` in a desktop viewport. Sidebar is visible left, stage in the middle, SourceRail on the right (once an answer completes).
2. Resize to < 768 px (below `md:`): sidebar disappears, a new top bar with a hamburger appears; tap → Sheet slides in from the left with the full session list.
3. Stream an answer with citations. Below `lg:` (< 1024 px), a floating "Sources" button appears at bottom-right. Tap → Sheet slides in from the right with the Citation list.
4. Tap a `[N]` marker inside the answer. On mobile, the `PageViewer` now fills the screen edge-to-edge; on desktop it stays capped at `max-w-3xl` centered.
5. On `/sessions/new`, see the six suggested prompts. Click one → it fills the composer; press Enter to submit.

### 5. Exit-criteria grep

```bash
# Raw pixel utilities — should return nothing in web/components/
grep -RIn "p-\[[0-9]" web/components || echo "OK"
grep -RIn "rounded-\[[0-9]" web/components || echo "OK"

# Six prompts
grep -c '\bid:\s*"' web/lib/prompts.ts
```

Current state:
- Raw pixel grep → clean (existing bracket classes all reference CSS vars).
- Prompt count → `6`.

---

## Known caveats & follow-ups

1. **No pinch-to-zoom inside PageViewer on mobile.** The image scrolls with native overflow and that's the whole interaction. If users need to inspect the bbox closely, we'd want to add `touch-action: pinch-zoom` + possibly `react-zoom-pan-pinch` — queued for post-Phase 6 polish based on user feedback.

2. **Mobile sidebar doesn't auto-close on navigation.** Clicking a session inside the Sheet triggers the router push but the Sheet stays open until `setSidebarSheetOpen(false)` is called explicitly. Worth a tiny `useEffect` inside `MobileTopBar` that listens to `usePathname()` and closes when it changes. Not a blocker for Phase 6 exit.

3. **Token audit was done by inspection, not a CI gate.** §21 of the plan envisions a lint rule that rejects `p-[12px]`, `rounded-[4px]`, etc. — arbitrary *numeric* values. That rule isn't configured yet; once it is, all bracket classes that point at CSS vars (`p-[var(--...)]`, `rounded-[calc(var(--radius)*1.4)]`) will need an escape hatch. Phase 7 is a natural place to land the rule.

4. **`MobileTopBar` shows only the text "Prox".** It doesn't show a session title or doc status the way the desktop stage header does. If the product wants a per-session breadcrumb on mobile, surfacing it in the top bar is a small PR.

5. **Sheet animation classes depend on Tailwind's `data-*` variants.** The `data-open:animate-in` / `data-closed:animate-out` selectors work in Tailwind v4 via the `@theme` block — confirmed in `app/globals.css`. If you ever pin a different Tailwind version, verify these still compile.

6. **`p6_smoke.mjs` stays as a convenience.** Same rationale as previous phases — remove after committing if you prefer; the authoritative signal is `npm test`.

---

## Next phase

Per the plan §12 Phase 7 — **Legacy deletion:**

- Delete `POST /{id}/query/stream` on the backend.
- Delete `ReactArtifact.tsx`, the legacy `Artifact` type, `Source` type, `SourcesToggle` (tombstones from prior phases become real `git rm`s).
- Remove `NEXT_PUBLIC_AGENT_STREAM_ENABLED` — it's always on.
- Golden-frame test suite becomes the primary integration test.

Exit: `rg '"use-query-stream"' web/` empty, `rg '/query/stream"' web/` empty, the "defer deletion" items from Phase 3/4 handoffs are all resolved.

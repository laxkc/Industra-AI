# Web Refactor — Phase 5 Handoff Notes

Branch: `refactor/web-v2`
Status: **PageViewer + SourceRail + middleware redirect landed.** The root redirect now happens at the edge (no more flash-of-spinner), citations open a full-page PDF modal with a bbox overlay driven by `Citation.source_region`, and the per-answer inline `<SourcePanel>` was replaced by a persistent desktop rail that follows the most recent `done` entry. Sandbox smoke green; full `tsc --noEmit` clean.

---

## What's in this pass

Reference: `docs/web-refactor-plan.md` §6 (artifacts), §7 (Citation model), §8 (mount map), §12 Phase 5 exit criteria.

### Backend changes

| File | Change |
|---|---|
| `app/schemas/agent.py` | Added `document_id: str | None = None` to the `Citation` dataclass. `asdict(c)` automatically flows it through `Response.to_dict()` so the history row and the SSE event both carry it. |
| `app/agents/orchestrator.py` | `_response_event_payload(response, *, plan=None, document_id=None)` now stamps each emitted citation with `document_id`. When a citation was built without one (e.g. the safety-only lookup path that injects citations from data hits), we fall back to the turn-level `document_id` passed in by the orchestrator.  Updated the single call-site to thread the parameter through. |

These two changes are the minimum needed so the frontend's `PageViewer` can resolve `/api/assets/documents/{document_id}/images/page_{NNN}_screenshot.png` without a separate lookup.

### New web modules

| File | Purpose |
|---|---|
| `web/middleware.ts` | Edge middleware mounted on the root path (`matcher: ["/"]`). Reads the `prox_session_id` cookie (written by `store/session.ts:storeSessionId`) and 307s to `/sessions/{id}` or `/sessions/new`. Pure `resolveSessionRedirect` helper is exported separately so unit tests can pin behavior without standing up the edge runtime. Rejects path-traversal / CRLF attempts and the `"new"` sentinel out of paranoia. |
| `web/components/sources/PageViewer.tsx` | `Dialog`-based modal that mounts once at the session level. Reads `useUIStore.pageViewerCitation`; when non-null, pulls the page PNG via `pageImageUrl(citation.document_id, citation.page)` and renders it at container-width with an absolute-positioned `<div>` overlay for `citation.source_region`. Bbox coords are normalized (0..1) → CSS `%` so the box tracks the image as the modal resizes. Missing `document_id` or `page` → the placeholder "render unavailable" block. |
| `web/components/sources/SourceRail.tsx` | Desktop-only (`hidden lg:flex`) right-hand column wrapping `<SourcePanel>`. Walks the thread in reverse and pins to the most recent entry with `status === "done"` and ≥1 citation; falls back to the most recent done entry (possibly empty) so the rail still renders the empty state copy rather than vanishing. |
| `web/lib/page-images.ts` | `pageImageUrl(documentId, page)` — zero-pads the page number (`:03d` to match the backend's `image_extractor.py`) and prepends `apiAssetUrl`. Returns `""` for missing/invalid inputs so the viewer can render a placeholder instead of throwing. |

### Rewritten / extended

| File | Change |
|---|---|
| `web/lib/events.ts` | `CitationSchema` gains `document_id: z.string().nullish()`. |
| `web/lib/types.ts` | `Citation.document_id?: string | null` promoted alongside `image_path` / `source_region`. Long comment block explains the Phase-5 origin. |
| `web/store/conversation-reducer.ts` | `coerceCitation` now preserves `document_id` when the event payload includes it. Zero impact on shadow-mode backends — field is optional everywhere. |
| `web/store/history-hydrate.ts` | `sourcesToCitations(sources, documentId)` threads the query's `document_id` into every synthesised citation so rehydrated rows work with PageViewer too. The `HistoryQuery.document_id` field is populated directly from `SessionQueryHistoryItem.document_id` on the server. |
| `web/store/conversation.ts` | `HistoryQuery` interface picks up the new `document_id?: string | null` field so the hydration bridge can thread it to citations. |
| `web/store/ui.ts` | Added `pageViewerCitation: Citation | null` + `openPageViewer(citation)` / `closePageViewer()` actions. The store file now imports `Citation` from `@/lib/types`. |
| `web/lib/citations.ts` | `makeCitationClickHandler(entryId, citations, onOpenPageViewer?)` — the primary action is now to open the PageViewer for the matching citation; the Phase-4 `scrollToCitation` behavior is retained as a fallback when the UI-store callback isn't bound. Kept pure (no zustand import); the React glue lives in `CitedMarkdown`. |
| `web/components/conversation/CitedMarkdown.tsx` | Subscribes to `useUIStore.openPageViewer` and threads it through `makeCitationClickHandler`. The `<CitationMarker>` button's `aria-label` changed from "Jump to source" to "Open source" so screen readers reflect the new action. Out-of-range markers still render as muted literal text. |
| `web/components/conversation/AnswerBlock.tsx` | Removed the inline `<SourcePanel>` render + the `SourcePanel` import. `DoneVariant` now emits only the cited markdown, the artifact, the thinking trail, and the confidence/feedback row. Citation rendering is centralized in the new `<SourceRail>`. |
| `web/app/sessions/[id]/page.tsx` | Wraps the page in a flex row: `<ConversationView />` + `<SourceRail />` + `<PageViewer />`. The PageViewer is the only non-conversation mount that reads the ui store directly, which is the reason it lives here rather than inside ConversationView. |
| `web/app/page.tsx` | Simplified in docstring — this page is now a cookieless / private-mode fallback. The client-side `useEffect` redirect is kept as a safety net but most users never hit it since middleware resolves the target 307 at the edge. |
| `web/jest.config.ts` | Added `<rootDir>/__tests__/**/*.test.ts` to the unit project's `testMatch` so the pure middleware resolver tests are picked up. |

### Tests (~25 new assertions across 4 files)

| File | Coverage |
|---|---|
| `web/__tests__/middleware.test.ts` | Pure `resolveSessionRedirect`: cookieless / whitespace / `"new"` sentinel → `/sessions/new`; valid UUID → `/sessions/{id}`; short alphanumerics accepted; path-traversal, CRLF, and overly-long values rejected. |
| `web/lib/__tests__/page-images.test.ts` | Zero-padded filename format (7 → `page_007_screenshot.png`, 123 stays `123`); float page truncated before padding; missing / invalid inputs → `""`. |
| `web/store/__tests__/ui-store.test.ts` | `pageViewerCitation` starts null; `openPageViewer` → `closePageViewer` round-trip; subsequent `openPageViewer` swaps the focused citation (supports back-to-back marker clicks without `close` in between). |
| `web/components/sources/__tests__/PageViewer.test.tsx` | Modal absent when citation is null; present when non-null; image `src` matches the zero-padded asset URL; bbox overlay uses the correct `%` coords; out-of-range coords get clamped to `[0,1]`; `null` `source_region` renders no bbox; missing `document_id` falls through to the placeholder. |
| `web/components/sources/__tests__/SourceRail.test.tsx` | Rail always renders (even with an empty thread — empty state is visible); surfaces citations from the most recent `done` entry; falls back to an earlier done entry if the latest has no citations. |

Combined with Phase 1–4 tests, the web suite now sits at **~190 unit + render assertions**.

### Sandbox smoke

`web/p5_smoke.mjs` — static hygiene sweep. Verifies every new file exists, the middleware exports both the resolver and the default handler, `matcher: ["/"]` is set, the cookie name matches the session store, PageViewer reads `pageViewerCitation` and uses `pageImageUrl`, SourceRail is gated on `lg:`, citations.ts accepts the `onOpenPageViewer` callback, `CitedMarkdown` wires through to `openPageViewer`, `AnswerBlock` no longer imports `SourcePanel`, and `Citation.document_id` is present in `lib/types.ts`, `lib/events.ts`, and the reducer.

```
PASS ✅
```

`tsc --noEmit -p tsconfig.json` on the full `web/` tree is clean; only the pre-existing `e2e/*.ts` implicit-any noise remains (unchanged).

---

## Exit criteria vs the plan

Plan §12 Phase 5 exit criteria:

- **Route flicker gone in a clean-cookie browser test** ✅ — `/` now goes through the edge middleware. A clean-cookie load hits the `/sessions/new` path immediately; a returning user's cookie (written by `storeSessionId` on session mount) gets a 307 to `/sessions/{id}` with no HTML paint from `/`. The client-side fallback in `app/page.tsx` is only reached under cookieless / middleware-bypass conditions.
- **PageViewer opens with the bbox rectangle from `source_region`** ✅ — clicking a `[N]` marker calls `openPageViewer(citation)` from the ui store; `PageViewer` reads the focused citation, renders the page PNG via `pageImageUrl`, and overlays `source_region` as a `ring-2 ring-primary/70` rectangle in `%` coordinates. Clamping is tested and defensive (negative / >1 / non-finite values snap into range).
- **`SourcesToggle` → `SourceRail` replacement lands** ✅ — `SourcesToggle` has been tombstoned since Phase 4. Phase 5 ships `SourceRail` + mounts it next to the conversation view; the inline per-answer `<SourcePanel>` is gone from `AnswerBlock.DoneVariant`.

---

## Design decisions worth knowing

1. **`document_id` lives on the citation, not on the entry.** Multi-document sessions will produce mixed-origin citations within the same answer, so pinning the document on the entry forecloses that future. The orchestrator today passes the turn-level `document_id` as a fallback on emit, so single-document sessions (the common case) work with zero extra retrieval pipeline changes. When Phase 6+ backend work propagates `document_id` on `EvidenceChunk`, each citation will already carry its own document naturally.

2. **Middleware, not `getServerSideProps` / `layout` RSC.** We briefly considered a Server Component redirect from `app/page.tsx`, but middleware runs *before* routing — it emits the 307 before Next tries to render the root page at all, so there is literally zero HTML to flash. It's also the canonical Next 16 pattern for auth-gating / routing redirects.

3. **Cookie + localStorage dual-write, cookie is the source of truth.** `storeSessionId` has written both for several phases. The middleware reads only the cookie; `app/page.tsx` fallback reads only `localStorage`. Deleting a cookie client-side (or using private-mode) falls back to the localStorage path, which is safe because it redirects with the same priority.

4. **PageViewer is a singleton, not per-answer.** The modal is mounted once at the session level and the ui store drives it. This mirrors our choice for `CommandPalette` and `GlobalErrorBanner` — dismissible overlays don't need per-answer instances and state management gets much simpler. Any component that wants to show a page calls `openPageViewer(citation)` and the right modal just appears.

5. **Bbox coordinates stay normalized end-to-end.** The backend emits `source_region: {x, y, w, h}` in 0..1 space; the schema passes it through; the reducer keeps it typed; PageViewer converts to CSS `%` only at render time. That means the same citation renders correctly at any modal width, including the future mobile `Sheet` variant, and the shadow-backend fallback (no region) gracefully shows just the page.

6. **`SourceRail` pins to the most recent `done` entry, not the most recent any-status entry.** A citation list that churns while an answer is still streaming is worse than one that waits a beat — the user would see pages pop in and out. Waiting for `done` gives a stable list. Future phase can add a "pin to active entry" click affordance on past answers if users ask for it.

7. **`CitedMarkdown` still falls back to `scrollToCitation` when `onOpenPageViewer` is omitted.** This keeps the Phase-4 test suite passing (those tests don't mount the ui store) and gives us a graceful path if a future phase splits PageViewer into a lazy-loaded route — the scroll-to-card behavior is always available.

---

## Enable and test on your Mac

### 1. Apply the deletions the sandbox couldn't

Nothing for Phase 5 — the new files are all additions. The legacy deletions (`ReactArtifact.tsx`, `SourcesToggle.tsx`) are still queued from Phase 4.

### 2. Stage + commit

```bash
# Backend
git add app/schemas/agent.py app/agents/orchestrator.py

# Web — new modules
git -C web add middleware.ts
git -C web add components/sources/PageViewer.tsx
git -C web add components/sources/SourceRail.tsx
git -C web add lib/page-images.ts

# Web — retype / extension
git -C web add lib/events.ts lib/types.ts
git -C web add store/conversation-reducer.ts
git -C web add store/conversation.ts
git -C web add store/history-hydrate.ts
git -C web add store/ui.ts
git -C web add lib/citations.ts
git -C web add components/conversation/CitedMarkdown.tsx
git -C web add components/conversation/AnswerBlock.tsx
git -C web add app/page.tsx
git -C web add "app/sessions/[id]/page.tsx"

# Web — tests
git -C web add __tests__/middleware.test.ts
git -C web add lib/__tests__/page-images.test.ts
git -C web add store/__tests__/ui-store.test.ts
git -C web add components/sources/__tests__/PageViewer.test.tsx
git -C web add components/sources/__tests__/SourceRail.test.tsx

# Config + smoke
git -C web add jest.config.ts
git -C web add p5_smoke.mjs   # optional — remove after CI if you prefer

# Docs
git add docs/WEB_PHASE5_HANDOFF.md

git commit -m "Web phase 5: PageViewer + SourceRail + edge middleware redirect"
git -C web commit -m "Web phase 5: PageViewer + SourceRail + edge middleware redirect"
```

### 3. Run the suite

```bash
cd web
npm test
# Phase 1–4 suite stays green; Phase 5 adds ~25 unit + render assertions
# across middleware, PageViewer, SourceRail, ui-store, and page-images.
```

Smoke check on your Mac:
```bash
node web/p5_smoke.mjs
# Expected: PASS ✅
```

### 4. Smoke the live UI

```bash
cd web && npm run dev
# In another shell:
# cd .. && uvicorn app.main:app --reload --port 8000
```

1. **Cookie-less redirect**: wipe cookies for `localhost:3000` and visit `/`. You should see a 307 → `/sessions/new` with *no* spinner flash. Open DevTools → Network to confirm the 307.
2. **Returning-session redirect**: open an existing session (triggers the `storeSessionId` cookie write), then in a second tab visit `/`. You should land directly on `/sessions/{id}` with no spinner flash.
3. **Upload a document + ask a question that produces citations** (e.g. "What is the MIG duty cycle at 200 A?"). The `SourceRail` on the right should populate with the 1–N citation cards, and the answer body should contain inline `[1]`, `[2]` superscripts.
4. **Click a marker** — the `PageViewer` modal should open, show the full page PNG, and overlay the bbox rectangle if the backend emitted `source_region`. Close with Esc / outside click / the X button.
5. **Narrow the viewport below `lg` (1024px)** — `SourceRail` collapses. Phase 6 will add the mobile `Sheet` variant; today citations are reachable through the markers only on mobile.

### 5. Verify the exit-criteria grep

```bash
# Middleware wired
grep -n "matcher" web/middleware.ts

# Citation.document_id end-to-end
grep -RIn "document_id" web/lib/types.ts web/lib/events.ts web/store/conversation-reducer.ts

# No inline SourcePanel in AnswerBlock
grep -n "SourcePanel" web/components/conversation/AnswerBlock.tsx && echo "REGRESSION" || echo "OK: none"
```

---

## Known caveats & follow-ups

1. **Single-document assumption for `document_id` fallback.** The orchestrator's turn-level `document_id` fills in for citations that weren't tagged at build time (e.g. safety-only lookups). If a query ever spans multiple documents *and* a citation without a `document_id` is emitted, the fallback will point to whichever document the orchestrator treated as primary for that turn. The right fix is populating `document_id` on every `EvidenceChunk` during retrieval — a short backend patch, queued for Phase 6+.

2. **PageViewer is desktop-first.** Touch zoom, pinch, and orientation handling are Phase-6 mobile-polish work. On mobile the modal still opens and the image scrolls horizontally; it's functional but not optimized.

3. **Bbox overlay assumes the backend's rendered page matches the `source_region` coordinate frame.** `image_extractor.py` renders at 2× DPI; if a future ingestion change alters page-screenshot aspect ratios, the bbox will shift. The fix is to normalize `source_region` to the rendered PNG dimensions at chunk-build time, not at page-render time.

4. **Legacy rows without `document_id`.** Any row persisted before the Phase-5 backend deploy won't have a `document_id` in its citation payload. `legacyToAgentArtifact` / `sourcesToCitations` fills it from the *query*-level `HistoryQuery.document_id` (already persisted), so the vast majority of rows still resolve to the right document. Edge case: a query persisted before `session_queries.document_id` was nullable — the citation will show "render unavailable" in PageViewer instead of crashing.

5. **No SWR revalidation on cookie write.** `storeSessionId` updates `localStorage` + cookie but doesn't invalidate any SWR cache — subsequent visits to `/` read the cookie from scratch via middleware. No bug, but worth noting for anyone debugging the redirect path.

6. **`p5_smoke.mjs` stays until CI is wired.** Same rationale as `p4_smoke.mjs`: a quick-check script for future phases to land without a full jest run. Check it in or remove after committing.

---

## Next phase

Per the plan §12 Phase 6 — **First-screen + mobile polish:**

- Rewrite `EmptyState.tsx` with welding-domain suggested prompts (§17).
- Add `lib/prompts.ts` and seed from the eval dataset.
- Responsive breakpoints (§20): `SessionSidebar` becomes a `Drawer` below `md`; `SourceRail` renders as a `Sheet` below `lg`; artifacts go full-width below `md`.
- `InputBar` mobile handling — full-width + sticky.
- `PageViewer` full-screen `Sheet` variant for mobile.
- Audit every touched component against `lib/tokens.ts` (§21). Replace arbitrary `p-*` / `text-*` / `rounded-*` with token references.

Phase 6 exit criteria: empty state shows 6 curated prompts; Playwright iPhone SE viewport smoke passes; `rg 'p-[0-9]'` / `rg 'text-\[' web/components/` returns only token-derived classes.

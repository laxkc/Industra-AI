# Web Frontend Refactor Plan v5 — "Welding Assistant Wireframe"

> **Supersedes** `docs/web-refactor-plan-v4.md` for UX/UI scope.
>
> v4 was a pipeline plan: Message contract, state machine, event queue, render batching. **All of v4's invariants stay intact.** v5 adds the hand-drawn B&W welding-assistant UI on top of the v4 foundation. Where v4 asked "is the data flowing right?", v5 asks "is the answer *legible at the machine, with gloves on*?"

---

## 0. Read this section first

### 0.1 What the wireframe prescribes (three axes)

The pasted wireframe (see `docs/wireframes/welding-assistant-v1.html` — canonical reference; commit verbatim) is three prescriptions in one document:

| Axis | Prescription |
|---|---|
| **Aesthetic** | Pure B&W on warm paper. 1.4px solid ink borders. 2px offset drop shadows (no blur). Paper grid body background at 32px. Caveat for display, Kalam for body, IBM Plex Mono for labels/stamps. No hue anywhere — state is signalled by border weight + icon, not colour. |
| **Information architecture** | Sidebar (sessions + capability shortcuts + docs) → header with type crumb → chat canvas → pinned input row. Onboarding = mandatory doc upload. Sidebar sessions grouped by response type. Mobile collapses sidebar to a drawer. |
| **Response grammar** | Every assistant answer is a **typed block** inside the message: `stamp → title → body → supporting line → citation`. Six block kinds — text · diagram · flowchart · calculator · configurator · image+context — plus clarification / empty / loading / error. Output first, explanation second. |

v5 delivers all three. The loudest is the aesthetic, but the load-bearing one is the response grammar because it maps 1:1 onto v4's `Message.parts[]`.

### 0.2 What v5 is not

- **Not a rewrite.** Next.js App Router, Zustand, SWR, shadcn primitives, v4 pipeline — all kept.
- **Not a backend pivot.** v5 itemises its coordination points (§12) and ships client-side fallbacks for each.
- **Not a redesign of already-landed v4 internals.** `Message`, the turn state machine, the event queue, the 50 ms render batching stay untouched.
- **Not a move to dark mode.** The aesthetic is B&W on paper. Dark mode is **removed** (§11).

### 0.3 What stays identical to v4

The seven v4 invariants (Transport · Parser · Auth · Validation · Event-pipeline · State-machine · Message-contract) continue to hold. No v5 PR violates them.

v5 adds an **eighth invariant**:

> **8. Block-grammar invariant.** Every assistant `MessagePart` whose type is not `token_stream` renders through the shared `<Block>` primitive and emits the DOM shape `stamp → title → body → (supporting line)? → (citations)?`. A renderer that bypasses `<Block>` is a bug.

---

## 1. Target state in one paragraph

The shop-floor operator lands on an onboarding screen that asks them to drop a machine PDF. The system indexes it, drops them into chat with four starter questions rendered as chips. They tap "Settings for 1/8" aluminum MIG" — a chip, not typed. The assistant streams a result-first calculator block: "21 V" and "400 IPM" in giant Caveat, KV mono rows below, a supporting line, then `SOURCE · OmniPro_manual.pdf p.48` in muted mono. They're holding gloves; every tap target is ≥44px; there's no colour anywhere on the screen — just ink on paper. They save the session. The sidebar groups it under "Settings". They come back tomorrow and it's right where they left it.

Everything in v5 serves that paragraph.

---

## 2. Gap inventory (current state → wireframe state)

Grouped by area. Each row is an item that must land.

### 2.1 Design tokens

| Current | Target | Gap |
|---|---|---|
| shadcn palette via oklch (light neutrals) | B&W ink (#111 / #2b2b2b / #888 / #c9c7c0) + paper (#fafaf7 / #f3f1ea / #e8e5db) | Token rewrite; remap `--background`, `--foreground`, `--primary`, `--border`, `--ring`, surfaces |
| `--radius: 0.75rem` (shadcn default) | `--hand-radius: 3px` for primitives; rounded-full only on chips | Primitives opt into narrow radius; chips keep pill shape |
| `shadow-[0_14px_34px_rgba(17,17,17,0.07)]` (soft blur) | `2px 2px 0 var(--ink)` (hard offset) | Every primitive shadow rule replaced |
| `font-sans: system-ui` | Kalam / Caveat / IBM Plex Mono via `next/font/google` | Three fonts subset + CSS variables |
| Plain body bg | 32px paper-grid via layered linear gradients | `body::before` or direct body `background-image` |
| No annotation layer | Dashed-line annotations (dev-only, `NEXT_PUBLIC_DESIGN_MODE=1`) | New optional overlay component |

### 2.2 Information architecture

| Current | Target | Gap |
|---|---|---|
| Dark (oklch 0.11) sidebar, flat session list | Paper sidebar, grouped sessions by response type, capability shortcuts on top, docs section | `SessionSidebar.tsx` rebuild; new `CapabilityRail`, `DocsSection`, `SessionsGroup` children |
| Header: `title + spacer + icons` | Header: `title + type-crumb + spacer + icons` | Add crumb slot; source from `session.primaryResponseType` (new field) |
| No mobile drawer | Drawer slides over canvas on `☰`, auto-dismiss on selection | Sheet-based mobile drawer, separate code path from desktop |
| No onboarding | Mandatory doc upload before first chat | New `/onboarding` route + middleware gate |

### 2.3 Response grammar

| Current | Target | Gap |
|---|---|---|
| Each part renderer owns its chrome | Shared `<Block>` primitive wraps every part | New `components/blocks/Block.tsx`; every renderer refactored to consume it |
| Citations rendered once per message at the end | Citations rendered per block in `Block.Footer` | Contract extension: `citation_set` attached at part granularity, not message granularity |
| Calculator: one layout | Calculator: C1 stacked OR C2 result-first, chosen by `variant` | `CalculatorArtifact` splits into two sub-components; variant driven by payload hint |
| Configurator: one layout | Configurator: X1 form / X2 result-first / X3 dial | `ConfiguratorArtifact` branches; new `DialReadout` SVG component |
| Flowchart: Mermaid-rendered | Flowchart: F1 decision-tree Mermaid OR F2 guided Q&A one-step-at-a-time | New `GuidedQAArtifact`; Mermaid re-themed to B&W |
| Diagram: SVG with callouts | D1 canvas+legend / D2 stepped-slides / D3 hotspots | `SvgDiagramRenderer` gains three layout modes |
| Image: one layout | I1 side-by-side detail / I2 inline callouts | `ImageArtifact` gains callout-pins variant |
| Clarification: single card | CL1 inline / CL2 chips / CL3 modal | `ClarificationCard` becomes a router over three layouts |

### 2.4 States

| Current | Target | Gap |
|---|---|---|
| Generic `Loader2` spinner | Plan-aware skeleton matching the expected block shape | `AnswerSkeleton` consumes the `plan` event to pre-shape the skeleton |
| Error: generic `ErrorBlock` | Error block with stamp, short reason, Retry + Edit-question buttons | Rewrite; no stack, no "sorry" text |
| Empty state: existing `EmptyState.tsx` | Caveat "What do you need?" headline + 4 capability chips | Replacement render |
| Cancelled: no explicit UI | "Cancelled" block with Resume button | New block type wired to state-machine `cancelled` state |

### 2.5 Onboarding + docs

| Current | Target | Gap |
|---|---|---|
| No upload flow | O3 conversational upload block inside the first assistant message; O4 indexing progress; O5 ready summary with starter chips | New `/onboarding` route, `UploadBlock`, `IndexProgress`, `ReadySummary`, `ManageDocsView` |
| No doc management | Sidebar "Manage docs" → list view with Replace/Remove per file | New view, new API wrappers |
| No citations | Every factual block cites `doc_id + page` in mono-xs | Part-level citation contract + UI |

### 2.6 Mobile + accessibility

| Current | Target | Gap |
|---|---|---|
| Partial mobile (existing `MobileTopBar`) | M1/M2/M3 — drawer, full-width canvas, reflowed block grids | Drawer component; breakpoint-conditional block layouts |
| Standard tap targets | ≥44px tap, ≥80px chip — glove-friendly | `--tap-size` token; enforced via lint in CI |
| Reduced-motion partially handled | Full reduced-motion: no cursor blink, no skeleton pulse, no token fade | `prefers-reduced-motion` guard on every animation |
| Light theme + dark-mode plumbing | Single B&W theme; optional `body.high-glare` for shop glare | Remove `next-themes`, `ThemeProvider`; add glare toggle |

---

## 3. Contracts added/extended by v5

### 3.1 New: the block contract

**File:** `docs/block-contract.md` (ratified before Phase W-B begins).

Every assistant-side renderer of a `MessagePart` (except `token_stream`, which streams inline) emits this DOM:

```
<Block>
  <Block.Stamp>CALCULATION</Block.Stamp>        ← mono-xs uppercase, always present
  <Block.Title>Duty cycle</Block.Title>         ← Caveat display-md, always present
  <Block.Body> … part-specific … </Block.Body>  ← ≤ 3 visual primitives
  <Block.Support> … supporting line … </Block.Support>   ← ≤ 2 lines, optional
  <Block.Footer>
    <Block.Citations sources={…} />             ← mandatory for factual parts
  </Block.Footer>
</Block>
```

Rules:

1. **Stamp + title mandatory.** Zero exceptions. A block without both is a lint failure.
2. **Title before body.** Never reverse. "Output first, explanation second" is the wireframe's load-bearing principle.
3. **Body ≤ 3 visual primitives.** Counting rule: one `<img>` / SVG / chart / KV-table / flowchart = one primitive. A calculator with a result card + three input rows = 2 primitives (result card, inputs group).
4. **Supporting line ≤ 2 lines.** If you need more, you're writing narrative; move it to a `text` part.
5. **Citations last.** Always at the bottom of the block, never mid-body. Rendered in Plex Mono 10px, `--ink-faint`.

Enforcement: `web/__tests__/block-lints.test.tsx` renders every part-renderer with a fixture and asserts the DOM shape via data-testids. A PR that ships a renderer without stamp+title breaks CI.

### 3.2 Extended: the Message contract

v4's `Message.parts[]` is unchanged. v5 extends it in two ways:

- **Part-level `variant` metadata.** Each part may carry `variant: string` in its payload. Renderers switch on it (e.g. calculator `"stacked" | "result-first"`, configurator `"form" | "result-first" | "dial"`, diagram `"canvas" | "stepped" | "hotspots"`, image `"side-by-side" | "callouts"`, flowchart `"tree" | "guided"`, clarification `"text" | "choices" | "form"`). Backend sets when known; client defaults when absent.
- **Part-level `citations[]`.** `citation_set` parts become attachable **to other parts**, not only as standalone. The reducer rolls a `citation_set` event into the preceding factual part when its `part_ref` matches. Standalone `citation_set` is deprecated but kept for backward compat through one release.

Both extensions are backward compatible with v4; zod schemas grow optional fields.

### 3.3 Extended: the state machine

No new states. One new rule:

- `verifying → done` transitions the block view from "streaming skeleton" to "final Block". Renderers observe this transition; they don't observe individual token events.

### 3.4 New: the doc-corpus contract

**File:** `docs/doc-corpus-contract.md`.

Defines:

- `Document { id, filename, type: "manual" | "wiring" | "spec" | "other", pages, status: "indexing" | "ready" | "error", addedAt }`.
- `DocumentIndexEvent { docId, progress: 0..1, currentPage?, done, error? }` — SSE stream from `/docs/uploads/:id/index`.
- `StarterQuestion { label, type: "wiring" | "troubleshoot" | "settings" | "calculate", seedPrompt }`.
- `Citation { docId, filename, page, section? }`.

Zod schemas at `lib/schemas/docs.ts`. REST wrappers at `lib/api/docs.ts`.

---

## 4. Phases — overview

```
W-A. Design tokens + primitives          (S)  paper/ink tokens, fonts, reskin 6 UI primitives
W-B. Block primitive + part renderer rewire (M)  every part through <Block>
W-C. Sidebar + header IA                 (M)  S6 hybrid sidebar, type-crumb header
W-D. Response variants first pass        (M)  T1, D1, F2, C2, X2, I2 — one variant per type
W-E. States + clarifications             (S)  plan-aware skeleton, three clarify layouts, error
W-F. Onboarding                          (L)  upload, indexing, ready, manage-docs
W-G. Mobile pass                         (M)  drawer, reflow, safe-area
W-H. Part-level citations                (S)  move citations into Block.Footer; enforce
W-I. Polish + drift guard                (S)  annotation dev layer, token lints, bundle audit
W-J. Response variants second pass       (M)  T2, D2, D3, F1, C1, X1, X3, I1 (optional)
```

Dependency graph:

```
W-A ──┐
      ├─→ W-B ──┬─→ W-D ──→ W-J
      │         ├─→ W-E
      │         ├─→ W-H
      │         └─→ W-G
      └─→ W-C ──→ W-F
           (docs-section needed in sidebar for F)
I runs in parallel after H.
```

Exit criterion for each phase: visible in the acceptance subsection + green tests. Per memory "run phase exit-criterion tests before advancing."

---

## 5. Phase W-A — Design tokens + primitive re-skin

### 5.1 Invariants closed
New invariant 8 scaffolded (still requires W-B to go live).

### 5.2 Scope

**5.2.1 — Tokens.** Rewrite `app/globals.css` `:root` block. Add the hand-drawn scale (`--ink`, `--ink-soft`, `--ink-faint`, `--ink-ghost`, `--paper`, `--paper-2`, `--grid`, `--hand-shadow`, `--hand-shadow-soft`, `--hand-border`, `--hand-border-thin`, `--hand-border-dashed`, `--hand-radius`, `--tap-size`). Remap `--background → var(--paper)`, `--foreground → var(--ink)`, `--surface-elevated`, `--surface-muted`, `--surface-chip`, `--surface-sidebar`, `--border`, `--ring`, `--primary`, `--primary-foreground`, `--muted-foreground` to the B&W scale. **Keep token *names* identical** so downstream utility classes (`.sidebar-*`, `.composer-*`, `.empty-state-*` — 1300 LOC) continue to resolve.

**5.2.2 — Paper grid.** Add `body` background: two stacked linear gradients at 32px spacing using `--grid`. Opt-out via `body.no-grid`. Respects `prefers-reduced-motion` (no animation, grid stays).

**5.2.3 — Fonts via `next/font/google`.** In `app/layout.tsx`:
  - `Caveat` with `weight: ['500','700']`, `variable: '--font-hand-display'`, `display: 'swap'`, `subsets: ['latin']`.
  - `Kalam` with `weight: ['300','400','700']`, `variable: '--font-hand'`.
  - `IBM_Plex_Mono` with `weight: ['400','500']`, `variable: '--font-mono-stamp'`.
  - Attach all three `.variable` classNames to `<html>`.
  - Point `--font-sans → var(--font-hand), system-ui, …`; `--font-heading → var(--font-hand-display), …`; `--font-mono → var(--font-mono-stamp), …`.

**5.2.4 — Reskin six UI primitives:**

- `components/ui/button.tsx`: variants become `outline` (paper bg, ink text) and `solid` (ink bg, paper text), both with 1.4px ink border + 2px offset shadow. Keep existing variant names as aliases mapped to these two shapes. Active state translates shadow to 0 0 0 (press-in feel).
- `components/ui/input.tsx`: 1.2px ink border, 3px radius, offset shadow on `:focus-visible` (no blur ring).
- `components/ui/card.tsx`: 1.4px border, 2px offset shadow-soft, 3px radius.
- `components/ui/badge.tsx`: `default` → `hand-tag` (rectangular, Plex Mono uppercase 10px, ink border). `secondary|outline|muted` → `hand-chip` (14px radius pill, Kalam body). `destructive|success|warning|info` → `hand-chip` (no hue; icon conveys state).
- `components/ui/dialog.tsx`: `DialogContent` drops `rounded-[calc(var(--radius)*1.4)]` and `ring-1`, adopts 1.4px ink border + offset shadow + 3px radius.
- `components/ui/sheet.tsx`: `SheetContent` drops `shadow-lg`, adopts ink border + offset shadow. Slide animations preserved.

**5.2.5 — Design-token export for JS consumers.** `lib/design-tokens.ts` exports `{ ink, inkSoft, inkFaint, inkGhost, paper, paper2, grid, tapSize }` mirroring CSS variables. Used by SVG renderers that can't read CSS vars at build time.

### 5.3 Files touched

`web/app/globals.css`, `web/app/layout.tsx`, `web/lib/design-tokens.ts` (new), `web/components/ui/{button,input,card,badge,dialog,sheet}.tsx`.

### 5.4 Files not touched in W-A

Every `.sidebar-*`, `.composer-*`, `.empty-state-*`, `.question-bubble`, `.turn-assistant-*`, `.answer-*`, `.artifact-*` utility class. Every component that consumes them. They absorb the warmer palette automatically and get their proper skin in later phases.

### 5.5 Acceptance criteria

- All primitives render hand-drawn (1.4px ink border, 2px offset shadow, Caveat display / Kalam body) on a warm paper background.
- `npx tsc --noEmit` clean.
- `npm test` passes (primitives have no unit tests; downstream component tests pass unchanged).
- Playwright snapshots re-baselined **once**, intentionally. Behavioural assertions pass unchanged.
- Bundle size ≤ pre-refactor (three fonts subset + no theme-switcher runtime).
- `rg "shadow-lg|shadow-xs|shadow-md"` under `components/ui/` returns zero hits.

### 5.6 Risks + rollback

| Risk | Mitigation |
|---|---|
| Warmer paper tokens cascade into dark-sidebar contrast loss | Sidebar keeps `--surface-sidebar: oklch(0.11)` explicitly — the token remap doesn't touch sidebar-specific vars. Sidebar flip is W-C. |
| Font loading FOUC on slow connections | `display: 'swap'`, preload Caveat + Kalam 400 via `<link rel="preload">` in layout. |
| Shadow stacking breaks existing elevation expectations | Audit every `shadow-*` Tailwind class in `components/` during W-A review; anything that was semantic becomes the hand shadow; anything that was decorative becomes none. |
| Re-baseline drops real visual regressions | Reviewer diff-checks the baselined snapshots one-by-one on the W-A PR. Never blind-accept. |

Rollback: single revert — the changes are isolated to ~8 files.

---

## 6. Phase W-B — Block primitive + part renderer rewire

### 6.1 Invariants closed
Invariant 8 (block-grammar) is live.

### 6.2 Scope

**6.2.1 — `components/blocks/Block.tsx`.** New component.

- Composable API: `<Block kind>`, `<Block.Stamp>`, `<Block.Title>`, `<Block.Body>`, `<Block.Support>`, `<Block.Footer>`, `<Block.Citations>`.
- `kind` propagates to a `data-block-kind` attribute for test selectors and dev-mode annotations.
- Internally: a `Sketch` wrapper (1.4px border + offset shadow) with children slotted via React context.
- `React.memo` by default; memoisation key is `(kind, stampText, titleText, bodyChildrenRef, supportText, citationsRef)`.

**6.2.2 — Wire every part renderer through `Block`.**

| Part type | Existing file | Action |
|---|---|---|
| `text` | `components/conversation/AnswerBlock.tsx` via `CitedMarkdown` | Wrap in `Block`; stamp = "ANSWER" or part-supplied; title = part-supplied or first sentence up to 6 words. |
| `token_stream` | `components/conversation/AnswerBlock.tsx` | Wrap in `Block`; body is the streaming text; stamp = part's expected kind (from `plan.output_type`). |
| `artifact.diagram` | `components/artifacts/SvgDiagramRenderer.tsx`, `MermaidArtifact` | Wrap. Stamp = "DIAGRAM". |
| `artifact.flowchart` | `components/artifacts/MermaidArtifact.tsx` | Wrap. Stamp = "FLOWCHART". |
| `artifact.calculator` | `components/artifacts/CalculatorArtifact.tsx` | Wrap. Stamp = "CALCULATION". |
| `artifact.configurator` | `components/artifacts/ConfiguratorArtifact.tsx` | Wrap. Stamp = "CONFIGURATOR". |
| `artifact.image` | `components/artifacts/ImageArtifact.tsx` | Wrap. Stamp = "IMAGE". |
| `artifact.card` | `components/artifacts/CardArtifact.tsx` | Wrap. Stamp = part-supplied. |
| `clarification` | `components/artifacts/ClarificationCard.tsx` | Wrap. Stamp = "CLARIFY". |
| `plan` / `evidence` / `tool_call` | `components/conversation/ThinkingChips.tsx`, `ThinkingTrail.tsx` | Not wrapped — these are meta (trail), not answer blocks. Keep chip rendering, reskin to hand-chip. |
| `verdict` | displayed inline in thinking trail today | Not wrapped. |
| `error` | `components/conversation/ErrorBlock.tsx` | Wrap. Stamp = "CAN'T REACH SERVER" / "CANCELLED" / reason-specific. Built-in Retry + Edit buttons. |

**6.2.3 — Delete the wrapping layout of `AnswerBlock.tsx`.** It becomes a `parts.map()` that dispatches to per-part renderers. Each renderer returns a `<Block>`.

**6.2.4 — Add block-lint test.** `web/__tests__/block-lints.test.tsx` renders every part-type fixture and asserts the stamp+title shape.

### 6.3 Files touched

`web/components/blocks/Block.tsx` (new), `web/components/blocks/__tests__/Block.test.tsx` (new), `web/components/conversation/AnswerBlock.tsx` (rewrite), `web/components/conversation/ErrorBlock.tsx` (wrap), `web/components/artifacts/*` (each wraps), `web/__tests__/block-lints.test.tsx` (new).

### 6.4 Acceptance criteria

- Every fixture message renders with visible stamp, title, body, optional footer.
- `block-lints.test.tsx` enforces the DOM shape.
- Existing Playwright scenarios pass unchanged (visual snapshots re-baselined for conversation shots).
- `rg -n "return <div className=\"artifact-card" web/components/artifacts` returns zero hits — everything is `<Block>`.

### 6.5 Risks + rollback

| Risk | Mitigation |
|---|---|
| Stamp text bikeshedding | Lock stamps in `docs/block-contract.md` as a fixed set: ANSWER / CALCULATION / FLOWCHART / DIAGRAM / CONFIGURATOR / IMAGE / CLARIFY / ERROR / CANCELLED / FIX / SETUP / PROCESS. |
| Artifact renderers vary wildly in payload shape | Each renderer still owns its body rendering; `<Block>` only provides chrome. |
| `React.memo` key instability → re-renders | Use stable refs from the message store; assert via a perf test under `lib/event-queue`'s existing 50 ms budget. |

Rollback: feature-flag `NEXT_PUBLIC_BLOCK_V2=1` during W-B; removed at end of phase.

---

## 7. Phase W-C — Sidebar + header IA

### 7.1 Scope

**7.1.1 — Rebuild `components/shell/SessionSidebar.tsx`** as three composed children:

- `<CapabilityRail />` — four chips: Wiring / Troubleshoot / Settings / Calculate. Click = `POST /sessions` with a seeded prompt, then navigate.
- `<DocsSection />` — "Manage docs" row + list of indexed docs (muted). Present only after onboarding.
- `<SessionsGroup />` — sessions bucketed by `session.primaryResponseType` (backend field; client fallback = latest message's part type).

Sidebar adopts paper palette: background `var(--paper)` with a dashed-hatching texture (135° `rgba(0,0,0,0.015)` 1px lines). Active row = 1px ink border + `--paper-2` fill + Kalam 700.

Collapsed state: 64px icon rail (S3). Toggle in header. State in `useUIStore`.

**7.1.2 — Header rewrite.** `components/shell/Header.tsx` gains:
- Title (Kalam 700)
- Type crumb (`· TROUBLESHOOTING` in mono-xs muted) — source from session
- Spacer
- Icon buttons (reset / settings)

**7.1.3 — Empty-state redesign.** `components/conversation/EmptyState.tsx` rewritten to Caveat headline + four capability chips. Replaces the existing three-card grid.

**7.1.4 — Seeded prompts.** `lib/capability-seeds.ts` maps capability → `{ label, icon, seedPrompt }`. Static content for W-C; backend-personalised later.

### 7.2 Files touched

`web/components/shell/SessionSidebar.tsx`, `web/components/shell/Header.tsx`, `web/components/shell/{CapabilityRail,DocsSection,SessionsGroup}.tsx` (new), `web/components/conversation/EmptyState.tsx`, `web/lib/capability-seeds.ts` (new), `web/app/globals.css` (sidebar utility classes updated to paper palette).

### 7.3 Backend coordination

- `session.primaryResponseType?: "troubleshoot" | "settings" | "calculate" | "wiring" | "other"` — optional field on session payload. Client falls back to latest-message part-type inference when absent.
- Seed prompt POST body: `{ capability: string, seed: string }` — plan-router picks it up as a system hint. Backend ignores unknown capabilities safely.

### 7.4 Acceptance criteria

- Sidebar renders on paper background with grouped sessions, capability chips, and docs section.
- Clicking a chip creates a new session and navigates; seeded prompt surfaces in the planner.
- Header shows type crumb when session has a `primaryResponseType`.
- Empty state shows capability chips, not the old three-card grid.
- Keyboard tab order: capability rail → docs → sessions → user footer → canvas → input.

### 7.5 Risks + rollback

| Risk | Mitigation |
|---|---|
| Backend `primaryResponseType` not ready | Client inference from `message.parts[last].type`. |
| Seed prompts produce poor planner output | Seeds stored in one file; iterate without touching components. |
| Paper sidebar contrast fails for muted text | AA audit built into the W-C PR. Muted = `--ink-faint` (#888), already passes AA on `--paper` (#fafaf7). |

Rollback: revert the W-C commit; sidebar falls back to dark v4 layout.

---

## 8. Phase W-D — Response variants first pass

### 8.1 Scope

Ship one variant per response type — the glove-friendliest / most-glanceable per type:

| Part | Variant shipped | Reason |
|---|---|---|
| `text` | **T1 · Stepped instructions** | Most welding answers are procedural. |
| `artifact.diagram` | **D1 · Canvas + legend** | Clearest for wiring. |
| `artifact.flowchart` | **F2 · Guided Q&A (one step)** | Lowest cognitive load on the shop floor. Big yes/no/unsure buttons. |
| `artifact.calculator` | **C2 · Result-first card** | Glanceability — giant Caveat result, KV inputs below. |
| `artifact.configurator` | **X2 · Result-first with inputs** | Same glanceability principle. |
| `artifact.image` | **I2 · Inline callouts** | One image + numbered pins + legend. |

### 8.2 Per-variant implementation notes

**T1 Stepped:** `CitedMarkdown` parses `#. ` prefixes into `<ol>`; Block body renders numbered KV rows.

**D1 Canvas + legend:** SVG renderer accepts a `legend` payload. Grid: `1fr 130px`. Mermaid retheme (B&W stroke+fill) for the canvas.

**F2 Guided Q&A:** new `GuidedQAArtifact`. Payload shape:
```
{ question, step: {current, total}, options: [{label, nextStep}], unsure? }
```
Renders one question + up to four 44px buttons. "Unsure" renders when backend flags low-confidence.

**C2 Result-first:** Calculator renders a giant Caveat number (computed client-side from the payload's `result` expression, evaluated only over numeric inputs — safe, no eval). Inputs below as mono chips, tappable to edit.

**X2 Result-first configurator:** `voltage`, `wireSpeed`, `gas` as three ink-bordered cards in a 3-col grid. Inputs a muted line below with `edit` affordance.

**I2 Inline callouts:** image + absolute-positioned numbered circles + KV legend. Numbered via backend payload.

### 8.3 Files touched

`web/components/artifacts/*` (each variant lives in the existing file, selected by `part.variant`), `web/components/artifacts/GuidedQAArtifact.tsx` (new).

### 8.4 Backend coordination

Every variant is **payload-driven**. Backend writes `variant: "result-first"` (etc.) into the artifact part. Client defaults per §8.1 when absent.

### 8.5 Acceptance criteria

- Fixture messages for each type render to visual parity with the wireframe.
- Variant selection: Playwright test asserts the DOM dispatch based on `variant` metadata.
- Every variant works within a 600px wide viewport (mobile dry-run in W-G).

---

## 9. Phase W-E — States + clarifications

### 9.1 Scope

**9.1.1 — Plan-aware skeleton.** `components/conversation/AnswerSkeleton.tsx` rewrite. Consume the current turn's `state-machine.state` + the `plan` event's `output_type`. Render:

- `planning` → "THINKING" block with 3 grey pulse rows.
- `retrieving` → "RETRIEVING" block with doc-chip placeholders.
- `streaming` → shape matches `plan.output_type`: if `calculator`, pre-render the two-row KV shape; if `diagram`, pre-render a grey rectangle matching the canvas aspect ratio; etc.
- `verifying` → final-shape block with all parts present; grey pulse on the verdict badge.

**9.1.2 — Three clarification layouts.** `components/artifacts/ClarificationCard.tsx` becomes a router:

```
switch (part.variant):
  "text"    → inline question message, no Block chrome
  "choices" → Block wrapper + 2–6 big buttons + "Unsure" when flagged
  "form"    → Block wrapper + multiple inputs + Cancel / Get-settings buttons
```

Default selection when `variant` absent:
- `choices.length === 0` → `"text"`
- `choices.length ≤ 6` → `"choices"`
- else → `"form"`

**9.1.3 — Error block rewrite.** `ErrorBlock` inside `<Block kind="error">`. Stamp from reason: `"CAN'T REACH SERVER"` / `"INVALID REQUEST"` / `"CANCELLED"` / `"BLOCKED"`. Two buttons: Retry (solid) + Edit question (outline). No stack, no "sorry".

**9.1.4 — Cancelled state UI.** New: `<Block kind="cancelled">` with Resume button. Wired to state-machine `cancelled → planning` transition when user clicks.

### 9.2 Files touched

`web/components/conversation/AnswerSkeleton.tsx`, `web/components/artifacts/ClarificationCard.tsx`, `web/components/conversation/ErrorBlock.tsx`, `web/components/conversation/CancelledBlock.tsx` (new), `web/store/conversation.ts` (add Resume action).

### 9.3 Acceptance criteria

- Each state has a distinct visual shape; skeletons pre-shape to the expected block.
- Playwright covers: empty, planning-skeleton, retrieving-skeleton, streaming, verifying, done, errored, cancelled-with-resume, clarify-text, clarify-choices, clarify-form.

---

## 10. Phase W-F — Onboarding (L)

### 10.1 Scope

**10.1.1 — Route + middleware.**

- New route: `app/onboarding/page.tsx`.
- Middleware addition in `middleware.ts`: on any request to `/sessions/*` or `/`, call `/api/onboarding-status` (a lightweight passthrough to backend `/docs` count). If zero docs, redirect to `/onboarding`. Result cached in a short-TTL cookie (`prox_onboarded=1`, 5 min).

**10.1.2 — O3 conversational upload.**

The onboarding route renders a single assistant message using the Block primitive:

- Stamp: "SETUP"
- Title: "Upload your manual, diagrams, or spec sheets"
- Body: upload zone component with four entry points — Drop / Browse / Paste URL / Bulk folder (Bulk optional v1)
- Support: "I'll only use what you upload. Add more anytime."
- Sidebar visible but disabled.
- Input row inert with placeholder "Add a doc before asking…".

**10.1.3 — O4 indexing progress.**

Component: `components/onboarding/IndexProgress.tsx`. Subscribes to `SSE /docs/uploads/:id/index`. Renders one row per doc with progress bar, filename, current action ("indexing 68%"). "+ Add another" button always visible.

**10.1.4 — O5 ready summary.**

After all docs reach `status: "ready"`: render a ready-state block with KV rollup (filename / page count / type) and a chip row of 4 starter questions fetched from `POST /docs/starter-questions`. Clicking a chip creates a session seeded with the starter prompt.

**10.1.5 — Manage docs.**

- New route `app/docs/page.tsx` — or an in-canvas view triggered by sidebar "Manage docs" row.
- Lists every doc with Replace / Remove.
- "+ Add document" always present.

### 10.2 API additions (`lib/api/docs.ts`)

- `listDocuments(): Promise<Document[]>`
- `uploadDocument(file: File): Promise<Document>` — multipart POST.
- `deleteDocument(id: string): Promise<void>`
- `replaceDocument(id: string, file: File): Promise<Document>` — convenience: delete + upload + re-bucket sessions.
- `streamIndexProgress(id: string): AsyncIterable<DocumentIndexEvent>` — SSE via shared `sseFetch`.
- `starterQuestions(): Promise<StarterQuestion[]>`.

### 10.3 Zod schemas (`lib/schemas/docs.ts`)

- `DocumentSchema`
- `DocumentIndexEventSchema`
- `StarterQuestionSchema`
- Registered for v4 drift-CI (Phase F).

### 10.4 Backend coordination

Full list in §12.2.

### 10.5 Acceptance criteria

- Fresh browser (no cookies) hits `/`, lands on `/onboarding`.
- Dropping a PDF begins indexing; progress updates live.
- Completion transitions to ready summary with 4 starter chips.
- Clicking a chip navigates to `/sessions/:id` with the prompt seeded.
- Returning the next day: cookie absent but backend reports `docs > 0` → user lands on `/sessions/new`.
- Manage docs view lists uploaded docs; Remove works with confirmation.

### 10.6 Risks + rollback

| Risk | Mitigation |
|---|---|
| Backend `/docs/uploads/:id/index` SSE not ready | Client polls `GET /docs/:id` every 2s as fallback. Shared `pollUntil` helper. |
| Large PDFs OOM the browser upload | Enforce 50 MB client cap; backend enforces server cap too. Chunked upload is a v2 concern. |
| Starter questions too generic | Client-side heuristic fallback: derive 4 chips from doc types (manual → "settings for X material"; wiring → "how do I wire Y"; etc.). |
| User tries to bypass onboarding | Middleware is authoritative; a direct link to `/sessions/:id` still redirects if doc count = 0. |

Rollback: remove the middleware redirect; app behaves as today (no doc gate).

---

## 11. Phase W-G — Mobile pass

### 11.1 Scope

**11.1.1 — Drawer sidebar.** `components/shell/MobileSidebarDrawer.tsx` — `Sheet` side=`left`. Triggered by `☰` button in mobile header. Auto-dismiss on session select. Full-height scroll.

**11.1.2 — Breakpoint ladder.** Defined in `lib/breakpoints.ts`:
- `< 600px` → M1/M2/M3 layouts.
- `600–1024px` → compact desktop: slim icon rail + chat canvas.
- `> 1024px` → full sidebar.

**11.1.3 — Block reflow.** Grid templates inside artifact bodies collapse under 600px:
- Calculator 3-col result grid → 2-col.
- Configurator side-by-side → stacked.
- Diagram + legend → stacked.
- Image + callouts → image full-width; legend below.

**11.1.4 — Safe-area insets.** Input row uses `padding-bottom: calc(12px + env(safe-area-inset-bottom))`.

**11.1.5 — Tap target enforcement.** `--tap-size: 44px` default, `32px` under `@media (pointer: fine)`. Primary buttons consume this token. ESLint rule (custom plugin) fails if a button sets explicit `h-*` below tap size outside a `pointer: fine` guard.

### 11.2 Acceptance criteria

- Playwright mobile scenarios (iPhone 14 viewport):
  - Drawer open/close
  - Full turn in each of T1, D1, F2, C2, X2, I2
  - Clarify-choices tap-through
  - Error + retry
  - Onboarding upload (mobile file picker)
- No horizontal scroll below 600px.

---

## 12. Phase W-H — Part-level citations

### 12.1 Scope

**12.1.1 — Contract extension.** `citation_set` parts gain optional `part_ref: string` pointing to the factual part they belong to.

**12.1.2 — Reducer update.** `store/conversation-reducer.ts`: on `citation_set` event, if `part_ref` matches the last part's id, merge into that part's `citations[]`; else append as a standalone part (legacy path).

**12.1.3 — Render via `Block.Footer`.** Every factual block's footer renders `Block.Citations` when the part has `citations.length > 0`. Format: `SOURCE · {filename} p.{page}[ · {filename2} p.{page2}]`. Plex Mono 10px muted.

**12.1.4 — Invariant lint.** `block-lints.test.tsx` asserts that every `calculator | configurator | text | diagram | image | flowchart` part's rendered block contains a `SOURCE ·` line or a `SOURCE · derived from inputs` fallback line.

**12.1.5 — PDF preview modal (stretch).** Click a citation → `PdfPreview.tsx` opens a Dialog with pdf.js rendering the cited page. If stretch out, ship later.

### 12.2 Acceptance criteria

- Every factual block shows a citation line.
- Clicking a citation either scrolls the in-block citation or opens the PDF preview (if shipped).
- `block-lints.test.tsx` fails if a factual renderer forgets to render the footer.

---

## 13. Phase W-I — Polish + drift guard

### 13.1 Scope

**13.1.1 — Annotation dev overlay.** `components/dev/AnnotationLayer.tsx`. Enabled by `NEXT_PUBLIC_DESIGN_MODE=1`. Renders dashed-line callouts next to components that set `data-annot="…label…"`. Hidden in prod.

**13.1.2 — Design-token CI guard.** New ESLint rule (custom plugin) + CI step: fail if any TSX/CSS file outside `app/globals.css` and `lib/design-tokens.ts` introduces a hex colour or `rgb(…)` outside the B&W scale. Exceptions require an allow-list entry with a comment explaining why.

**13.1.3 — Remove dark mode.** Delete `next-themes` dependency, `ThemeProvider` wrapper, every `dark:` class (ESLint fails on them post-phase), the `body.dark` and `@custom-variant dark` CSS.

**13.1.4 — `body.high-glare` glare mode.** Single-class toggle that darkens paper to `#efece4`. Settings toggle in header.

**13.1.5 — Bundle audit.** Size report pre/post. Target: unchanged or lower.

### 13.2 Acceptance criteria

- Lint rule triggers on a deliberately-introduced hex colour in a test PR.
- `rg "dark:"` under `web/` returns zero hits.
- Bundle size ≤ pre-refactor baseline.
- Glare mode toggle works end-to-end.

---

## 14. Phase W-J — Response variants second pass (optional)

Ship remaining wireframe variants: T2 (result + paragraph), D2 (stepped slides), D3 (hotspots), F1 (horizontal tree), C1 (stacked calc), X1 (form config), X3 (dial readout), I1 (side-by-side).

Driven by backend writing `variant: "…"` metadata. Pure renderer additions; no contract change.

Ship when usage data or ops feedback demands them. Not gating v5 completion.

---

## 15. Backend coordination (consolidated)

### 15.1 Sessions & planning

| Field / endpoint | Purpose | Phase | Client fallback |
|---|---|---|---|
| `session.primaryResponseType` | Sidebar grouping + header crumb | W-C | Infer from latest message part type |
| `POST /sessions { capability, seed }` | Capability-chip click → session seeded with prompt | W-C | Seed prompt client-side; backend sees a normal query |
| `plan.output_type` | Drives skeleton shape | W-E | `"text"` default |

### 15.2 Docs

| Endpoint / event | Purpose | Phase | Client fallback |
|---|---|---|---|
| `GET /docs` | List uploaded docs + page counts + type | W-F | (none — required) |
| `POST /docs/uploads` (multipart) | Accept PDF | W-F | (none — required) |
| `GET /docs/:id` | Poll status when SSE not present | W-F | Primary for v1 if SSE absent |
| `SSE /docs/uploads/:id/index` | Live progress | W-F | Poll `GET /docs/:id` every 2s |
| `POST /docs/:id/replace` | Replace a doc | W-F | Client = delete + upload |
| `POST /docs/starter-questions` | Four starter chips | W-F | Heuristic from doc types |

### 15.3 Parts

| Field | Purpose | Phase | Client fallback |
|---|---|---|---|
| `artifact.variant` | Select layout variant | W-D, W-J | Per-type default (§8.1) |
| `clarification.variant` | Select clarify layout | W-E | Choice-count heuristic |
| `citation_set.part_ref` | Attach citations to a specific part | W-H | Attach to last factual part |

### 15.4 Schema drift CI (v4 Phase F obligation)

Every schema in §15.1–15.3 gets a zod entry in `lib/schemas/*`. The drift-CI compares against backend schemas in `app/schemas/` on each PR. Mismatches fail CI.

---

## 16. Theming decision (documented)

**Removed:** dark mode.

**Rationale:** the hand-drawn aesthetic is a visual language. Inverting it to a dark variant requires a second set of design decisions (what does "offset shadow" look like in dark? how do you render paper?). That second language doubles the maintenance surface for no known user benefit. Ship one.

**Mitigation:** `body.high-glare` mode for users on glare-heavy floors — darkens paper to `#efece4`, keeps every other token. Ships in W-I.

**Bundle benefit:** `next-themes` + theme-provider code path deleted = ~12 KB gzipped saved.

---

## 17. Accessibility + glove-friendliness (consolidated)

| Requirement | Landing phase |
|---|---|
| Minimum tap size 44px (mobile), 32px (desktop with fine pointer) | W-G |
| Minimum 8px spacing between tap targets | W-G |
| Contrast AA on all text against paper | W-A (token choice) + W-C (sidebar flip) |
| Keyboard tab order: sidebar → canvas → input | W-C |
| `prefers-reduced-motion` respected: no token cursor blink, no skeleton pulse | W-E |
| Focus states: 2px ink offset outline (no blur) | W-A |
| `touch-action: manipulation` on buttons (removes 300ms delay) | W-A |
| Voice input on field (Web Speech API) | Stretch, W-J |
| Screen-reader: every Block stamp is an `<h3>` or `aria-level` | W-B |

---

## 18. File-level change log (projected)

### 18.1 New files

| File | Phase | Purpose |
|---|---|---|
| `lib/design-tokens.ts` | W-A | JS mirror of CSS tokens |
| `lib/capability-seeds.ts` | W-C | Chip → seed prompt map |
| `lib/api/docs.ts` | W-F | Doc REST wrappers |
| `lib/schemas/docs.ts` | W-F | Zod for docs |
| `lib/breakpoints.ts` | W-G | Breakpoint constants |
| `components/blocks/Block.tsx` | W-B | Block primitive |
| `components/shell/CapabilityRail.tsx` | W-C | Sidebar capability chips |
| `components/shell/DocsSection.tsx` | W-C | Sidebar docs section |
| `components/shell/SessionsGroup.tsx` | W-C | Grouped session list |
| `components/shell/MobileSidebarDrawer.tsx` | W-G | Mobile drawer |
| `components/artifacts/GuidedQAArtifact.tsx` | W-D | F2 variant |
| `components/onboarding/UploadBlock.tsx` | W-F | O3 upload |
| `components/onboarding/IndexProgress.tsx` | W-F | O4 progress |
| `components/onboarding/ReadySummary.tsx` | W-F | O5 ready |
| `components/docs/ManageDocsView.tsx` | W-F | Manage docs |
| `components/docs/PdfPreview.tsx` | W-H (stretch) | PDF citation preview |
| `components/dev/AnnotationLayer.tsx` | W-I | Design-mode overlay |
| `components/conversation/CancelledBlock.tsx` | W-E | Cancelled state UI |
| `app/onboarding/page.tsx` | W-F | Onboarding route |
| `app/docs/page.tsx` | W-F | Manage docs route |
| `docs/block-contract.md` | W-B | Block grammar rules |
| `docs/doc-corpus-contract.md` | W-F | Doc contract |
| `docs/wireframes/welding-assistant-v1.html` | W-A | Canonical mockup, versioned |
| `__tests__/block-lints.test.tsx` | W-B | Block lint suite |

### 18.2 Modified files (non-exhaustive)

| File | Phases | Nature |
|---|---|---|
| `app/globals.css` | W-A, W-C | Token remap, sidebar flip |
| `app/layout.tsx` | W-A | next/font |
| `middleware.ts` | W-F | Onboarding gate |
| `components/ui/{button,input,card,badge,dialog,sheet}.tsx` | W-A | Hand-drawn reskin |
| `components/shell/SessionSidebar.tsx` | W-C | Hybrid sidebar |
| `components/shell/Header.tsx` | W-C | Type-crumb slot |
| `components/shell/MobileTopBar.tsx` | W-G | Drawer trigger |
| `components/conversation/EmptyState.tsx` | W-C | Caveat headline |
| `components/conversation/AnswerBlock.tsx` | W-B | Block dispatch |
| `components/conversation/AnswerSkeleton.tsx` | W-E | Plan-aware skeleton |
| `components/conversation/ErrorBlock.tsx` | W-B, W-E | Block wrap + new stamps |
| `components/conversation/CitedMarkdown.tsx` | W-B, W-H | Stepped list mode; citation footer |
| `components/conversation/ThinkingChips.tsx` | W-B | Hand-chip reskin |
| `components/artifacts/*` (all) | W-B, W-D, W-J | Block wrap + variants |
| `store/conversation-reducer.ts` | W-H | part-level citation merge |
| `store/conversation.ts` | W-E | Resume action |
| `hooks/use-sessions.ts` | W-C | Grouping helper |
| `hooks/use-docs.ts` | W-F | New hook (or extend use-sessions) |

### 18.3 Deleted files

| File | Phase | Reason |
|---|---|---|
| `next-themes` dep + theme-provider wrapper | W-I | Dark mode removed |
| Legacy `ClarificationCard` monolith (if superseded by the router) | W-E | Replaced |
| Any `dark:` classes | W-I | Lint-enforced removal |

---

## 19. Testing strategy

### 19.1 Unit

- `Block` component: stamp/title presence, memo stability.
- Token exports: `lib/design-tokens.ts` round-trips CSS variable values.
- Capability seeds: every chip has a seed.
- Doc schemas: zod parses fixture docs.

### 19.2 Integration (jest)

- Each artifact renderer + Block shell renders every variant from fixtures.
- `block-lints.test.tsx` — stamp + title + footer invariant across all part types.
- Reducer: part-level citation merge.
- Middleware: onboarding redirect logic.

### 19.3 E2E (playwright)

Matrix:

| Scenario | Desktop | Mobile |
|---|:-:|:-:|
| Empty state → capability chip → first answer | ✓ | ✓ |
| Streaming full turn, each variant (6) | ✓ | ✓ |
| Clarify (text, choices, form) | ✓ | ✓ |
| Error + retry | ✓ | ✓ |
| Cancelled + resume | ✓ | ✓ |
| Onboarding upload + indexing + ready | ✓ | ✓ |
| Manage docs: add, replace, remove | ✓ | — |
| Keyboard-only navigation | ✓ | — |
| Screen reader (VoiceOver) full-turn walk | ✓ | — |

Phase-by-phase, **only the new scenarios added in that phase** block the phase; the rest of the suite runs as regression.

### 19.4 Visual

Playwright snapshots re-baselined **intentionally, once, per phase**. Reviewer diffs every snapshot. "Blind re-baseline" is never allowed.

### 19.5 Performance

From v4 §3.4 (carried over):
- 50 ms render cadence during streaming.
- ≤1 store update per 50 ms tick.
- ≤16 ms p95 frame time on a 500-token answer.

Re-checked in W-I.

---

## 20. Risks (consolidated)

| Risk | Probability | Impact | Mitigation | Owner phase |
|---|---|---|---|---|
| Hand-drawn reads as "unpolished" | M | H | User testing before W-C ships; fallback = tune ink weight down, chips up | W-C |
| Dark mode removal upsets users | L | M | One-time notice banner; glare mode escape hatch | W-I |
| Backend doc-index endpoints not ready | M | H | Client polls as fallback; heuristic starter chips | W-F |
| Mermaid resists B&W theme | M | M | Custom theme object first; hand-rolled flowchart renderer as fallback | W-D |
| Font FOUC on slow links | L | L | `display: swap`, preload Caveat+Kalam 400 | W-A |
| Variant payload drift between backend and client | M | M | Drift-CI (§15.4); client defaults catch every absent variant | W-D, W-J |
| Glove-target padding inflates desktop layout | L | M | `@media (pointer: fine)` ladder | W-G |
| Per-token re-renders regress during reskin | M | H | v4's 50 ms coalescing already in place; Block memo preserves stability | W-B |

---

## 21. Done when

v5 is complete when all of the following hold simultaneously:

1. All seven v4 invariants hold (unchanged from v4).
2. Invariant 8 (block-grammar) holds; `block-lints.test.tsx` passes.
3. `/onboarding` is mandatory for first-run; docs must exist before chat.
4. Every factual block shows a citation line.
5. Playwright matrix in §19.3 is green on desktop + mobile.
6. No `dark:` classes, no `next-themes`, no hex colour outside the B&W scale.
7. Bundle size ≤ pre-v5 baseline.
8. Manual smoke: a first-time user on iPhone can upload a PDF, ask "settings for 1/8 aluminum MIG", see the C2 block with a citation, and save the session — entirely thumb-only, gloves-optional.

---

## 22. Open decisions (still to lock before W-A starts)

| # | Question | Default if unanswered |
|---|---|---|
| 1 | Domain: welding-only or reusable skin across verticals? | Welding-only v1; abstract later if needed |
| 2 | Remove dark mode entirely? | Yes (§16) |
| 3 | PDF preview modal in W-H or later? | Deferred to W-J |
| 4 | Bulk folder upload in W-F v1? | Deferred — single-file + batch-select suffice |
| 5 | Photo attach wired to existing multimodal endpoint? | Yes; verify against `app/agents/*` |
| 6 | Session grouping source: backend field or client inference? | Client inference v1; backend later |
| 7 | Web submodule branch for W-A? | New branch `refactor/wireframe-va` in the submodule; parent bumped in a single PR |
| 8 | Re-baseline snapshots aggressively in W-A, or one-by-one review? | Aggressive, then diff-review the baselined PR |

Answers to 1, 2, 6, 7, 8 gate W-A. Others gate their respective phases.

---

## 23. Sequencing summary (one page)

```
W-A  Tokens + fonts + primitives      [1 PR, ~8 files]     ────► ship
W-B  Block primitive + renderers      [1 PR, ~15 files]    ────► ship
W-C  Sidebar + header + empty         [1 PR, ~8 files]     ────► ship
W-D  Variants first pass              [1 PR, ~8 files]     ────► ship
W-E  States + clarifications          [1 PR, ~5 files]     ────► ship
W-F  Onboarding                       [2 PRs, ~12 files]   ────► ship
W-G  Mobile pass                      [1 PR, ~6 files]     ────► ship
W-H  Part-level citations             [1 PR, ~4 files]     ────► ship
W-I  Polish + drift guard             [1 PR, ~6 files]     ────► ship
W-J  Variants second pass (optional)  [1 PR, ~6 files]     ────► ship when signal demands
```

Parallelisable: W-D/W-E/W-H can overlap at component level once W-B lands. W-C and W-F depend on each other (W-F needs a `DocsSection` in the sidebar), so W-C ships first.

Rough order-of-magnitude effort:

| Phase | Scope | Size |
|---|---|---|
| W-A | S | 1–2 days |
| W-B | M | 3–4 days |
| W-C | M | 3 days |
| W-D | M | 3–4 days |
| W-E | S | 2 days |
| W-F | L | 5–7 days (plus backend) |
| W-G | M | 2–3 days |
| W-H | S | 1 day |
| W-I | S | 1–2 days |
| W-J | M | 3–4 days (optional) |

Total ≈ 4–6 weeks front-end calendar time, assuming backend parallelism on W-F and variant metadata.

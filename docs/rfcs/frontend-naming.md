# RFC: Frontend naming convention — snake_case on the wire, snake_case in `web/`

**Status:** accepted
**Phase gate:** required before Phase F of `docs/web-refactor-plan-v4.md` can merge
**Authored:** 2026-04-18

---

## Context

`docs/api.md` §5 says:

> Wire format is `snake_case` (Python convention). The frontend uses `camelCase` internally and maps at the `lib/axios.ts` + typed API boundary.

The code in `web/` does not match that sentence. Every shape — `SessionResponse`, `DocumentResponse`, `SessionQueryHistoryItem`, `Citation`, `ToolInvocation`, the AgentEvent payloads in `lib/events.ts`, the store's `HistoryQuery`, `ConversationEntryV2` (retired in Phase B), every React component prop that flows out of an API wrapper — uses snake_case fields verbatim (`session_id`, `document_id`, `query_id`, `created_at`, `original_filename`, `has_artifact`, `chunk_id`, `pages_cited`, `source_tool`, `document_id`, `needs_clarification`, `clarification_question`, `cautious_mode`, etc.).

The doc has been wrong for a long time. Phase F of the v4 plan forces a choice because zod schemas added there need an unambiguous boundary semantics: either `.transform()` at `.parse()` time, or straight pass-through.

## Options considered

### Option A — Retrofit to camelCase (honour the doc)

- Every zod schema in `lib/schemas/*.ts` ends with `.transform()` that rewrites keys into `camelCase`.
- `lib/types.ts` and every `lib/api/*` return type is camelCase.
- Every component, hook, test, fixture, and store that reads a field flips: `session.session_id` → `session.sessionId`, `entry.query_id` → `entry.queryId`, `plan.needs_clarification` → `plan.needsClarification`, and so on.
- `api.md` §5 stays as written; the doc and the code finally agree.

**Pros.** Idiomatic TS. Future hires read familiar shapes. Lints against stray snake_case fields are trivial.

**Cons.** The diff is enormous. Every callsite flips. Every test fixture seeded with the wire shape is rewritten. History rows, SSE frames, and API responses still arrive as snake_case so the transform must be complete and tested per schema — drift is an ongoing maintenance burden. Phase F itself would balloon from "add validation" into "validation + codemod + fixture migration" and delay Phases G–K.

### Option B — Keep snake_case on the wire **and** in `web/` (update the doc)

- Zod schemas validate the wire shape verbatim; no `.transform()`.
- `z.infer<typeof Schema>` produces snake_case types; hand-rolled types converge on them over time.
- Every component and hook continues to read `session.session_id` etc., unchanged.
- `api.md` §5 is rewritten to say: *"snake_case on wire, snake_case in `web/` — one convention for transparency."*

**Pros.** Zero refactor. Phase F stays scoped to what it claims. Less drift surface: there is no camelCase↔snake_case map to maintain — the schema IS the wire. When a backend field is renamed, the type changes, tsc fails at the call site, and the fix is local.

**Cons.** TS idiom is slightly off (snake_case fields feel Python-flavoured). Shared frontend libraries / helpers that expect camelCase (few in this repo) stay at the edge.

## Decision

**Option B.**

The cost of Option A is paid across every component in `components/conversation/**`, `components/sources/**`, `components/shell/**`, every hook in `hooks/`, every test fixture, every snapshot, and every line of `lib/types.ts`. In exchange we get idiomatic TS style. The system — a domain-specific RAG frontend for a welder manual — doesn't return that investment. The same time is better spent on Phases G through K.

The argument that "the doc says so" is not sufficient; the doc is wrong, and wrong docs get fixed, not codebases. `api.md` §5 will be updated in the same commit that lands the first Phase F schema.

## Implementation consequences

1. Zod schemas in `lib/schemas/*.ts` have no `.transform()` and no `.camelcase()` helper. They pass the wire shape through unchanged.
2. `z.infer<typeof Schema>` is the canonical type. Hand-rolled interfaces in `lib/api/*.ts` and `lib/types.ts` converge on these in the same PR that adds the schema.
3. `api.md` §5 is rewritten to say: *"The wire format is snake_case (Python convention). The frontend preserves snake_case internally — no camelCase mapping. Where TypeScript's lint complains, use the doc-comment escape."*
4. An ESLint rule (added in Phase K) flags new hand-written camelCase fields that are transcribed from a wire payload — catches accidental drift without forcing a big rewrite.

## Revisit trigger

If frontend hires or the shared-component story materially change the cost/benefit — e.g., a third-party UI kit expects camelCase props — revisit this decision. Until then, Option B is load-bearing for every v4 phase after this one.

## References

- `docs/web-refactor-plan-v4.md` §10.1.4 (Phase F naming gate)
- `docs/web-refactor-plan-v3.md` §6.1.3 (original tension flagged)
- `docs/api.md` §5 (to be updated alongside the first Phase F schema PR)

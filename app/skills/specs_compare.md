---
version: 1
last_updated: 2026-04-19
intent: specs
preferred_output: table
token_cap: 1000
---
# Specs Compare Skill (Phase U)

## When used

Multi-entity, multi-attribute comparison queries that the planner
routes with `Intent.SPECS` + `OutputType.TABLE`.  Examples:

- "Compare MIG, TIG, and Stick welding specifications."
- "Difference between solid wire and flux-cored consumables."
- "Gas flow versus tension settings side-by-side."

The planner's `specs.comparison` rule (`app/agents/output_agent.py`)
catches the vocabulary that lands here.  If the prompt has a single
entity, prefer the `specs.spec` / CARD path instead.

## Required evidence

- At least one narrative chunk **per compared entity**.  For a
  three-way comparison this is usually three chunks; if retrieval
  returns fewer, list the missing entities in `unresolved[]` and
  produce a smaller table rather than inventing rows.
- Page citations from the **specifications** or **setup** sections of
  the manual (typically pages 7–33 for the OmniPro 220).

## Output rules

- `artifact_payload` is the canonical `{title, columns, rows}` shape
  documented in `docs/api.md §6.6`.  Every `row` array has exactly
  `len(columns)` cells — no more, no less.  Misaligned rows are
  dropped by the backend normaliser and logged; keep them aligned.
- **Prefer 2–6 columns** and 2–8 rows.  Column headers are short
  (≤ 20 chars).  Cells are plain strings — no markdown, no links.
- One row per compared entity; one column per attribute.  Canonical
  attribute ordering for welding comparisons:
  `Process | Supported Materials | Current Range | Duty Cycle (100%) | Max OCV`.
- Quote numeric values verbatim from the manual; never invent a
  value that isn't in a chunk or data hit.
- `answer_text` is a ≤ 40-word prose summary of what the table shows
  — not a restatement of every cell.

## Citations

- One citation per row (the page the row's data came from).  If the
  same page backs multiple rows, cite once.

## Fallback behavior

- If fewer than 2 entities appear in evidence, append
  `"single_entity_only"` to `unresolved[]`.  The backend can optionally
  re-route to CARD in a future phase; for now, produce a 1-row table.
- If a column's data is missing for one entity, cell value is `"—"`
  (em-dash) — never blank, never `null`.

## Safety

- No safety callouts — comparison output is informational.  If the
  prompt is safety-related ("compare safety warnings"), the planner's
  `safety.*` rules catch it before this skill runs.

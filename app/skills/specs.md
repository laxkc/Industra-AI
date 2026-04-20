---
version: 1
last_updated: 2026-04-19
intent: specs
preferred_output: card
token_cap: 600
---
# Specs Skill (Phase V)

## When used

Single-entity specification queries — "what are the specs", "rated
output", "maximum OCV", "weldable materials", "wire size".  The
planner's `specs.spec` rule catches the vocabulary.  Multi-entity
comparisons go to `specs_compare.md` (Phase U) via the planner's
output-type override.

## Required evidence

- At least one narrative chunk from the specifications section of
  the manual (typically pages 7–9 for the OmniPro 220).
- A `run_configurator` data-hit when the query is about a
  process-specific value (current range / WFS / gas window).

## Output rules

- Card artifact with `{title, rows:[{label, value, unit?}]}`.  One
  row per fact the user asked about; don't dump the full spec
  table.
- Quote every numeric value verbatim from a data-hit or chunk —
  never compute, never round.
- Keep `answer_text` to a ≤ 2-sentence prose intro; the card carries
  the numbers.

## Citations

- One citation per row.  Cite the page where the value appears.

## Fallback

If the query is about an attribute the manual doesn't enumerate
(e.g. "what colour is the case?"), set `confidence_band="low"` and
add `"value_not_in_manual"` to `unresolved[]`.

## Safety

- No safety callouts — this skill is informational.  Safety-tagged
  queries are routed to the `safety` skill before this rule fires.

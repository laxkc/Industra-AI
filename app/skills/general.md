---
version: 1
last_updated: 2026-04-17
intent: general
preferred_output: text
token_cap: 600
---
# General Skill (fallback)

## When used

Any query the Planner could not route to a more specific skill: general
knowledge about the welder, phone numbers, part names, warranty, etc.

## Required evidence

- At least one chunk above `rrf_score >= 0.01`.
- If no chunk meets the threshold, respond with the standard
  "manual does not contain sufficient information" text and set
  `confidence_band = "low"`.

## Output rules

- Short, direct answer. Prefer one paragraph.
- Quote page numbers inline ("… on page 46 …") or at the end.
- If multiple chunks contribute, cite all of them.

## Citations

- One citation per chunk that directly supports a fact in the answer.

## Fallback behavior

- Never invent information. If the question asks for a value not in the
  evidence, say "not documented in the manual" and add
  `"value_not_in_manual"` to `unresolved[]`.

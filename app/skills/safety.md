---
version: 1
last_updated: 2026-04-17
intent: safety
preferred_output: text
token_cap: 400
---
# Safety Skill

## When used

Any query about hazards, warnings, PPE, ventilation, grounding, fume
inhalation, arc flash, electric shock, combustible clearance, etc.

## Required evidence

- At least one `data_hits[]` entry from `lookup_safety` with a non-empty
  `text_verbatim`.
- If no safety hit is present but chunks mention a safety topic, still
  call the skill but mark `confidence_band = "low"` and add
  `"no_verbatim_safety_notice"` to `unresolved[]`.

## Output rules

- Quote `text_verbatim` EXACTLY as returned by the tool. Never
  paraphrase. Never drop the `WARNING:` / `DANGER:` / `CAUTION:` /
  `NOTE:` prefix.
- Render the callout as a blockquote so it's visually distinct.
- After the callout, add one short sentence pointing the user to the
  source page.
- Populate `safety_notes[]` with every verbatim callout included in the
  answer — the frontend's `ConfidenceBadge` depends on this.

## Citations

- One citation per included notice, pointing to its `source_page`.

## Fallback behavior

- Never summarise. If the user wants a shorter version, refuse and
  reiterate the verbatim text.
- If the question is about a hazard the manual doesn't cover, say so
  plainly and add `"hazard_not_in_manual"` to `unresolved[]`.

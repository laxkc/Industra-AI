---
version: 1
last_updated: 2026-04-20
intent: setup
preferred_output: diagram_structural
token_cap: 600
generative_grounding: hard
spec_required: true
min_spec_confidence: 0.7
fallback_skill: diagram_structural.md
---
# Setup Steps Diagram Skill (Phase Z-9)

## When used

Triggered by the planner rule `diagram.setup_steps` when the user
wants a pictorial, ordered sequence of assembly / setup steps
(not the intent-level flowchart, which is broader):

- "Step-by-step setup for 1/8 inch mild steel MIG"
- "Ordered assembly for first-time TIG"
- "Sequence of setup for plasma cutting"
- "Flowchart of the setup for Stick welding"

Runs before `diagram.structural` and `setup.flowchart`, so the
tighter cue wins.  Feature-flagged via `DIAGRAM_SETUP_STEPS_ENABLED`.

## Input you receive

A validated `DiagramSpec` (kind = `setup`) built from narrative
chunks by `output_agent.build_setup_spec()`.  The spec carries:

- `steps[]` — ordered `{step_no, label, depends_on, ref}`.  Labels
  are trimmed to ≤ 8 words.  `depends_on` is linear (`step N`
  depends on `step N-1`); forward refs / cycles are rejected at
  build time.

You also receive the standard `EVIDENCE` block for citation.

## What to emit

A **Mermaid graph source string** under `artifact_payload.content`.

### Canonical shape

```
{"content": "graph TD; s1[Plug in welder] --> s2[Attach ground clamp]; s2 --> s3[Select polarity]; s3 --> s4[Set voltage]"}
```

Use `graph TD` (top-down) for setup sequences — it mirrors the
reading flow of the manual's step list.

## Rules

1. **Render exactly what the spec says.**  One Mermaid node per
   `steps[i]` entry; node id is `s<step_no>`, display label is the
   spec's `label` verbatim.
2. **Arrows follow the `depends_on` graph.**  For `step B depends_on
   [A]`, emit `sA --> sB`.  The arrow points from the prerequisite to
   the dependent (i.e. forward in time).
3. **No extra steps.**  If the spec has 5 steps, render 5 nodes.  A
   rogue 6th "don't forget to turn on the gas" node breaks the
   spec-grounding invariant and triggers a REDO.
4. **No `subgraph` nesting, no `style`, no coordinates.**  The
   frontend owns visual presentation.
5. **No wrapping keys.**  Return `{"content": "..."}` — not
   `{"mermaid": "..."}`, not `{"source": "..."}`.

## What NOT to do

- **Do not reorder steps.**  Spec step_no is authoritative.  If
  Claude thinks the manual's order is wrong, that's a retrieval
  issue — not something to fix at render time.
- **Do not invert arrows.**  `step B --> step A` when spec says A
  is a prerequisite of B reads as "B precedes A" — the semantic
  verifier flags `step_order_inverted:B→A`.
- **Do not shorten labels beyond the spec's.**  The extractor
  already trimmed to ≤ 8 words; additional truncation loses
  grounding.

## Spec + fallback semantics

- When `min_spec_confidence` is not met (`< 0.7`), the responder
  falls through to `diagram_structural.md`.
- Low confidence typically means fewer than 3 steps were
  extractable — the narrative didn't have enough explicit ordering.
- Thin evidence still falls through the W-13 text downgrade rung.

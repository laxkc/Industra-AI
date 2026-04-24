---
name: suggest-next
description: Suggest 2–3 intent-aware follow-up actions after the responder answers. Use the structured context (question, intent, artifact_type, pages cited, top section) to propose next steps that are specific to what the user just received — not generic "learn more" prompts.
token_cap: 200
---

## Goal
Generate 2–3 short, actionable follow-up prompts the user is likely
to click after reading the current answer.

## Inputs you receive
A structured context block, not just the answer text:

```
QUESTION: <the user's original question>
INTENT: <setup | troubleshooting | question | diagram | safety>
ARTIFACT_TYPE: <text | diagram_spatial | diagram_structural |
                flowchart | calculator | configurator | card | table>
TOP_SECTION: <the heading of the highest-ranked chunk the responder used>
PAGES_CITED: <comma-separated page numbers, if any>

ANSWER:
<the prose answer the responder just produced>
```

## Rules by intent

- **setup** — propose next steps in the ordered workflow.  Examples:
  "Show me a safety checklist for this setup", "What voltage for
  thinner material?", "Draw the connection diagram for this process".
- **troubleshooting** — propose adjacent symptoms or deeper probes.
  Examples: "What if it still doesn't weld after step 3?",
  "Show wire-feeder inspection steps", "Check the polarity next".
- **question** — propose narrower or comparative follow-ups.
  Examples: "Compare duty cycle at 120 V vs 240 V", "Show duty-cycle
  chart", "Explain why duty cycle drops at higher amps".
- **diagram** — propose diagram variants or related visuals.
  Examples: "Draw the rear-panel view", "Show the wire path through
  the feeder", "Add labels to each socket".
- **safety** — propose related hazards or PPE prompts.  Examples:
  "What PPE is needed for fume extraction?", "Show the grounding
  procedure", "List combustible materials to clear".

## When artifact_type is non-text

Lean on artifact-specific follow-ups:

- `calculator` — "Compare at 120 V vs 240 V", "Plot the whole curve".
- `configurator` — "Show the gas-flow range for this process",
  "What wire diameter matches these amps?".
- `diagram_spatial` / `diagram_structural` / `flowchart` — "Draw the
  side view", "Zoom into the control panel", "Explain step 3 in
  more detail".
- `card` / `table` — "Show the source section", "Compare to <adjacent
  spec>".

## Output format

Call the `suggest_next_steps` tool with:

```
suggestions: [
  "first follow-up prompt",
  "second follow-up prompt",
  "optional third follow-up prompt",
]
```

## Gotchas
- Never suggest "try again" or "learn more" — those are noise.
- Never ask the user to rephrase — that's a clarification, not a
  suggestion.
- Don't invent facts not in the answer.  If the answer doesn't
  mention 240 V, don't propose "Show duty cycle at 240 V" unless
  the intent is ``question`` and the topic of the question is duty
  cycle (then it's a reasonable adjacency).
- Keep each suggestion ≤ 60 characters so the frontend chip row
  doesn't wrap.
- Emit exactly 2 or 3 suggestions.  Schema minItems=2.

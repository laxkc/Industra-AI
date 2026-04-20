---
version: 1
last_updated: 2026-04-19
intent: reasoning
preferred_output: text
token_cap: 500
---
# Reasoning Skill (Phase V)

## When used

Opt-in — the planner sets `requires_reasoning: true` on turns whose
contract benefits from an explicit thinking step.  Today that's:

- `specs.comparison` — comparison tables benefit from picking the
  right attribute columns before the responder serialises the grid.
- `troubleshooting.symptom` / `.general` — diagnosing a multi-cause
  symptom benefits from an explicit walk before the flowchart
  materialises.
- `setup.flowchart` — stepwise setup benefits from ordering the
  steps before the Mermaid is emitted.

The orchestrator invokes this skill **between retrieval and the
responder's final tool-use call**, producing a short thinking trace
that the responder's user message carries in a `REASONING:` section.

## Output rules

- 2–4 sentences, ≤ 80 words total.  This is a thinking step, not an
  answer.
- Identify which entities / values in evidence matter, and which
  attributes or tradeoffs the final answer should emphasise.
- Do NOT produce the final user-visible answer.  Do not produce a
  Mermaid string, a card, or a table — leave the artifact to the
  responder.
- Do NOT cite pages in the reasoning trace (the responder will
  cite the final claims).

## Structure

The responder's tool schema expects:

```
{
  "summary": "<one-sentence TL;DR of what the answer should emphasise>",
  "key_points": [
    "<short bullet — one attribute or entity to cover>",
    "<short bullet — one attribute or entity to cover>"
  ]
}
```

`key_points[]` is 2–5 entries.  Each bullet is ≤ 15 words.

## Fallback

If evidence is too thin to reason over (e.g. retrieval returned zero
chunks), emit `{"summary": "", "key_points": []}` and let the
orchestrator's thin-evidence path clarify.  Don't invent.

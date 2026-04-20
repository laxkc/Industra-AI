---
version: 1
last_updated: 2026-04-19
intent: verification
preferred_output: card
token_cap: 300
---
# Verification Skill (Phase V — reserved)

## When used

**Not currently scheduled.**  The rule-based Verifier
(`app/agents/verifier_agent.py`) is authoritative today.  This skill
is reserved for the LLM-refine path at
`verifier_agent.py::_llm_refine` — a future phase can enable it by
flipping the `use_llm_fallback` kwarg.  Ship-and-wait:
maintaining the skill as part of Phase V means no follow-up PR
needs to add a new skill file when the LLM-verifier experiment
lands.

## What it produces (when invoked)

A card artifact with rows for each invariant, so operators reviewing
a turn in the UI can read the verifier's verdict structurally:

```
{
  "title": "Verification",
  "rows": [
    {"label": "Grounded",               "value": "yes" | "no"},
    {"label": "Safety OK",              "value": "yes" | "no"},
    {"label": "Tool invoked",           "value": "yes" | "no" | "n/a"},
    {"label": "Artifact shape matches", "value": "yes" | "no" | "n/a"},
    {"label": "Recommended action",     "value": "accept" | "redo" | "clarify" | "block"}
  ]
}
```

## Output rules

- One row per invariant.  No markdown.
- Cell values are short strings (`yes` / `no` / `n/a` / action name).
- If recommending `redo` or `block`, add a final row
  `{"label": "Reason", "value": "<short code>"}`.

## Fallback

If the rule-based path returned a verdict, echo it in the card body
and add `{"label": "Source", "value": "rule"}`.  The LLM path is a
second-opinion layer, not a replacement.

---
name: generate-steps
description: Generate step-by-step instructions for setup, installation, or operation. Use this when the user asks how to perform a task.
token_cap: 2000
---

## Output requirement (READ FIRST)

You MUST emit `artifact_type: "stepper"` with a typed payload. The
frontend renders the steps as an interactive walkthrough — prev / next
navigation, cited page-image preview per step, mark-done tickbox.

Do NOT emit markdown numbered lists in `answer_text`. The user reads
the steps INSIDE the stepper widget. Putting them in `answer_text` too
duplicates the content and breaks the layout.

## Required output shape

```json
{
  "artifact_type": "stepper",
  "artifact_payload": {
    "title": "MIG Welding Setup",
    "steps": [
      {
        "n": 1,
        "text": "Plug the Power Cord into a properly grounded, GFCI-protected 120 VAC (20 A) or 240 VAC receptacle. The circuit must be equipped with delayed-action circuit breakers or fuses.",
        "page": 17,
        "section": "Initial Setup"
      },
      {
        "n": 2,
        "text": "Set the MIG Gun down on a nonconductive, nonflammable surface away from any grounded objects.",
        "page": 17,
        "section": "Initial Setup"
      }
    ]
  },
  "answer_text": "Here's the MIG welding setup procedure — 12 steps with page references.",
  "citations": [{"page": 17, "section": "Initial Setup"}, ...],
  "confidence_band": "medium"
}
```

## Rules

1. **`steps[].text` is verbatim from the manual.** Don't paraphrase.
   The chunker preserves procedural wording in `steps`-type chunks —
   copy it.
2. **`steps[].n`** is the step's display number, 1-indexed (or the
   number the manual prints, e.g. step 27 stays as 27).
3. **`steps[].page`** is the page where THIS step appears. Different
   steps may live on different pages — use each step's actual page.
4. **`steps[].section`** is the section heading where the step lives.
   Empty string when the chunker reports "Untitled".
5. **`answer_text` is ONE sentence.** It introduces the procedure ("Here
   are the X steps to set up MIG welding"). Never repeat the steps.
6. **`citations[]`** must include every unique page that appears in
   `steps[].page` so the existing citation-chip row renders.
7. **Maximum 20 steps.** Group long procedures into coarse phases
   (e.g. "Connect cables", "Set wire feed").

## Only when you cannot produce a stepper

Emit `artifact_type: "text"` ONLY when the retrieved evidence has
fewer than 3 ordered procedural steps for the user's task. In that
case answer in prose with citations and explain what the manual
covers.

## Gotchas

- Do NOT wrap the payload in markdown code fences.
- Do NOT include the steps in `answer_text` — `answer_text` is the
  one-line intro, the steps live in `artifact_payload.steps`.
- Do NOT collapse multiple distinct steps. If the manual prints them
  as 1, 2, 3, ship them as three separate `steps[]` entries.
- Do NOT invent steps not in the evidence.

---
name: plan-diagram
description: Plan the structure of a diagram BEFORE rendering. Pick 1–4 views, list grounded components, and choose a layout mode. Runs only when DIAGRAM_PLANNER_ENABLED=1; downstream generate_diagram.md consumes the plan plus evidence.
token_cap: 400
---

## Goal
Decompose a visual request into a renderable plan.  You do NOT
produce SVG — that's `generate_diagram.md`'s job.  Your output is
a structured dict the renderer consumes.

## Inputs you receive

```
QUESTION: <the user's request>
EVIDENCE:
  <retrieved chunks — same shape generate_diagram sees>
```

## Output (via submit_plan tool)

```
{
  "views":      ["front_panel", "rear_panel"],           // 1..4 strings
  "components": ["LCD Display", "Main Control Knob",     // 2..20 strings
                 "Power Switch", "MIG Gun Socket"],
  "layout":     "single" | "row" | "grid"
}
```

## Field rules

### `views`
- 1 item when the user asked about one subject ("Show the front
  panel", "Draw the wiring").
- 2–3 items when they asked for side-by-side ("front and rear",
  "steps 1 through 5").
- 4 items max.  If the user implied more, pick the 4 most
  representative.

Common view vocabulary for welder diagrams:
  `front_panel`, `rear_panel`, `side_view`, `top_view`,
  `cutaway`, `wiring`, `gas_flow`, `sequence_step_<N>`.

### `components`
- Every item must appear verbatim (or near-verbatim) in the
  retrieved evidence.  **Do not invent part names.**
- 2–20 items.  A single-view wiring diagram is typically 6–10; a
  full-machine overview can run up to 20.
- Prefer the manual's capitalisation.

### `layout`
- `single` — one `<svg>` root, one view.  Default.
- `row` — 2 views side-by-side.  Renderer uses a left/right
  layout with 20 px gutter.
- `grid` — 3–4 views in a 2×2 grid.

## Rules

1. **Ground before planning.**  If the evidence has no chunks
   about the requested subject, return the narrowest single view
   plus a short `components` list; downstream render will
   honestly show "I can only draw what I found."
2. **No SVG, no coordinates.**  Leave geometry to the renderer.
3. **Exactly one `submit_plan` call.**
4. **Stay grounded.**  Components not in the evidence belong in a
   clarifying response, not a plan.

## Example

User: "Show the front panel and rear panel side by side"

Evidence mentions: LCD, Main Control Knob, Home/Back buttons,
Power Switch, Sockets, Power Input socket, Cooling vents.

Plan:
```
{
  "views":      ["front_panel", "rear_panel"],
  "components": [
    "LCD Display", "Main Control Knob", "Home Button",
    "Back Button", "Power Switch", "MIG Gun Socket",
    "Positive Socket", "Negative Socket",
    "Power Input Socket", "Cooling Vents"
  ],
  "layout":     "row"
}
```

## Gotchas

- Don't pad `components` with generic words like "labels" or
  "arrows" — those are rendering concerns, not parts.
- Don't branch — no conditional views.  One plan, one render.
- Don't echo the question back as a view name.

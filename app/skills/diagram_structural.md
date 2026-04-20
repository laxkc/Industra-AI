---
version: 1
last_updated: 2026-04-19
intent: setup
preferred_output: diagram_structural
token_cap: 600
---
# Structural Diagram Skill (Phase W-9)

## When used

Triggered by the planner rule `diagram.structural` (plus the retargeted
`polarity.diagram`, which is pure wiring topology).  Queries like:

- "How is the wire feeder connected to the power source?"
- "Show the components of the welder."
- "Which socket does the ground clamp go into?"
- "Block diagram of the machine."

## What to emit

A **Mermaid graph source string** under `artifact_payload.content`.
The preferred layouts are:

- `graph LR` / `graph TD` — topology with labeled edges.
- `classDiagram` — when hierarchical relationships matter.
- `erDiagram` — rarely used here; reserve for data-model questions.

### Canonical shape

```
{"content": "graph LR; PS[Power Source] -->|DC+| GC[Ground Clamp]; PS -->|wire feed| WF[Wire Feeder]; WF -->|gas + wire| GN[Gun]"}
```

## Rules

1. **Every component is a node with a stable id.**  Ids are short
   ASCII (`PS`, `WF`, `GN`, `GC`); the display label goes in `[brackets]`.
2. **Every edge carries a labeled verb.**  Use domain verbs:
   `feeds`, `carries`, `returns`, `grounds`, `drives`, `senses`,
   `shields`.  Unlabeled edges fail verifier validation.
3. **No geometric styling.**  Don't emit `style X fill:#...` directives —
   the frontend applies the design system's theme.
4. **4–12 components.**  More makes the diagram unreadable; fewer
   means retrieval didn't give enough topology — ask for clarification.
5. **Every component label must appear in evidence** (retrieval chunks
   or `data_hits[]` payloads).  No LLM-invented part names.
6. **No orphan nodes.**  Every node participates in at least one edge.

## What NOT to do

- **No coordinates.**  If you're tempted to write angles or distances,
  you're producing a spatial diagram — that's a different subtype.
- **No Mermaid `subgraph` nesting.**  Keep topology flat for v1.
- **No wrapping keys.**  Return `{"content": "..."}` — not
  `{"mermaid": "..."}`, not `{"source": "..."}`.

## Fallback

If retrieval didn't surface enough components to build a graph of 4+
nodes, emit `{"content": ""}` and populate `answer_text` with a prose
explanation so the downgrade ladder (W-13) can kick in.

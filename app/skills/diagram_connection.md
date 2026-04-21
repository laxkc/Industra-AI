---
version: 1
last_updated: 2026-04-20
intent: setup
preferred_output: diagram_structural
token_cap: 500
generative_grounding: hard
spec_required: true
min_spec_confidence: 0.7
fallback_skill: diagram_structural.md
---
# Connection Diagram Skill (Phase Z-3)

## When used

Triggered by the planner rule `diagram.connection` when the user asks
how parts of the welder connect to each other:

- "How do I connect the MIG torch?"
- "Where does the ground clamp plug in?"
- "Connection diagram for 7018 Stick."
- "Which socket for the TIG electrode?"

The rule runs above `diagram.structural` and `polarity.diagram` so a
connection-specific question routes here first.  Feature-flagged via
`DIAGRAM_CONNECTION_ENABLED`.

## Input you receive

A validated `DiagramSpec` (kind = `connection`) built deterministically
from evidence by `output_agent.build_connection_spec()`.  The spec
carries:

- `components[]` — the machine, torch, workpiece, and process-specific
  parts (wire feeder / filler rod / gas train).  Every component has
  a stable `id`, a canonical `kind`, a `label`, and a `label_ref`.
- `sockets[]` — two sockets on the machine (`electrode_socket`,
  `ground_socket`) with their manual-terminology labels.
- `connections[]` — the edges.  Every edge has `from_id`, `to_id`,
  `label`, and a grounding ref; the electrode-bearing edge also has
  `polarity` (`DCEP` / `DCEN` / `AC`) sourced from `lookup_polarity`.

You also receive the standard `EVIDENCE` block for citation.

## What to emit

A **Mermaid graph source string** under `artifact_payload.content`.

### Canonical shape

```
{"content": "graph LR; m[Welder] -->|electrode DCEP| t[Torch]; m -->|ground clamp| w[Workpiece]; g[Gas bottle] -->|CGA outlet| r[Regulator]; r -->|gas inlet| m"}
```

Use `graph LR` (left-to-right) for connection diagrams — it keeps the
signal flow readable when the component count is ≥ 5.

## Rules

1. **Render exactly what the spec says.**  Do NOT add, rename, or drop
   components, edges, labels, polarities, or cable types.  The spec is
   the contract; Claude renders it, Claude does not plan it.
2. **Use the spec's `id` values for node ids** and the spec's `label`
   for the display text in square brackets.
3. **Every edge label matches `connections[i].label` verbatim.**  When
   the edge declares a polarity, the rendered label already carries
   the `(DCEP)` / `(DCEN)` / `(AC)` suffix from the spec — don't
   duplicate it.
4. **Socket labels are documented in the spec's `sockets[]`** — include
   them in the edge label when the machine↔torch / machine↔workpiece
   edges make the polarity assignment unambiguous; otherwise rely on
   the polarity-suffixed electrode edge.
5. **No coordinates, no `subgraph` nesting, no `style` directives.**  The
   frontend owns visual presentation.
6. **No wrapping keys.**  Return `{"content": "..."}` — not
   `{"mermaid": "..."}`, not `{"source": "..."}`.

## What NOT to do

- **Do not invent components.**  If the spec has 4 components, render
  4 nodes.  A user asking about a MIG torch connection should not see
  a TIG filler rod appear.
- **Do not swap polarity.**  If the spec says the electrode edge is
  `DCEP`, render `DCEP`.  The semantic verifier (Z-7) will REDO the
  render on mismatch.
- **Do not drop the ground edge.**  Every connection diagram has at
  least two edges (electrode + ground); missing either fails the
  structural validator (W-12 `structural_too_sparse`).

## Spec + fallback semantics

- When `min_spec_confidence` is not met (`< 0.7`), the responder falls
  through to `diagram_structural.md` — this skill is NOT the fallback.
- When the spec's `degraded` band fires (`[0.4, 0.7)`), render with
  the spec as normal; the frontend badges the artifact "Low-confidence
  diagram" so the user knows.
- Thin evidence still falls through the W-13 text downgrade rung.

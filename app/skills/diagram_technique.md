---
version: 1
last_updated: 2026-04-20
intent: setup
preferred_output: diagram_spatial
token_cap: 700
generative_grounding: soft_with_constraints
spec_required: true
min_spec_confidence: 0.7
fallback_skill: diagram_spatial.md
---
# Technique Diagram Skill (Phase Z-10)

## When used

Triggered by the planner rule `diagram.technique` when the user asks
about how to hold the torch, travel speed, direction, or weave/stringer
motion:

- "What angle for 7018 Stick flat weld?"
- "Travel speed for MIG on 240 VAC?"
- "Push or drag for TIG?"
- "Weave or stringer on vertical joints?"
- "What angle for a stringer bead on aluminum?"

Runs before the generic `diagram.spatial` so technique-specific
cues land on the deterministic spec path.  Feature-flagged via
`DIAGRAM_TECHNIQUE_ENABLED`.

## Input you receive

A validated `DiagramSpec` (kind = `technique`) built by
`output_agent.build_technique_spec()` via three parallel extraction
paths.  Any ONE of these fields may be populated:

- `numerics[]` — `{quantity, value, unit, ref}`.  Angles, travel
  speeds, stickout, arc length.  Every value is grounded in
  evidence.
- `direction` — `{kind, ref}` where `kind ∈ {push, drag, uphill,
  downhill}`.
- `motion` — `{kind, ref}` where `kind ∈ {weave, stringer, oscillate}`.

You also receive:

- `anchors[]` — default positional hints for `torch` and `workpiece`
  (relative coords inside the viewBox).
- `EVIDENCE` — standard citation block.

## What to emit

An **inline SVG source string** under `artifact_payload.content`.

### Canonical shape

```
{"content": "<svg viewBox='0 0 240 200' xmlns='http://www.w3.org/2000/svg'><line x1='60' y1='40' x2='60' y2='140' stroke='black'/><text x='70' y='40'>Torch</text><text x='70' y='140'>Workpiece</text><text x='70' y='90'>15 deg</text></svg>"}
```

## Rules

1. **Every spec-declared numeric value appears verbatim in a `<text>`
   element.**  Spec says `{value: 15, unit: "deg"}` → SVG includes
   `15 deg` or `15°`.  Drift is caught by the W-11 grounding check
   (soft-with-constraints tier) and by Z-7's `missing_technique_label`
   when the spec declares a direction / motion.
2. **When the spec sets `direction`, include its canonical kind in
   SVG text.**  The verifier expects the literal token (`push`,
   `drag`, `uphill`, `downhill`).  Writing "forehand" instead of
   "push" is a missing-label violation.
3. **When the spec sets `motion`, include its canonical kind.**
   (`weave`, `stringer`, `oscillate`.)
4. **Use the spec's anchors as layout hints, not mandates.**  Scale
   coordinates into the viewBox; keep the torch→workpiece
   orientation recognisable.
5. **Explicit viewBox.**  `viewBox='0 0 W H'` with `W, H > 0`.  The
   W-12 spatial validator rejects SVGs without one.
6. **No wrapping keys.**  Return `{"content": "..."}` — not
   `{"svg": "..."}`, not `{"source": "..."}`.

## What NOT to do

- **Do not invent numerics.**  If the spec has `numerics=[]`, do NOT
  add a "15 deg" label anywhere.  The user asked "push or drag" —
  they don't need a fabricated angle.
- **Do not substitute synonyms.**  The canonical kinds (`push`,
  `stringer`, etc.) are what the verifier looks for; using an alias
  in the SVG text trips `missing_technique_label`.
- **Do not use `<script>`, `<foreignObject>`, or `on*` attributes.**
  The frontend SVG sanitiser strips them; the W-12 validator counts
  their presence as a `spatial_svg_sanitize_violation`.

## Spec + fallback semantics

- When `min_spec_confidence` is not met (`< 0.7`), the responder
  falls through to `diagram_spatial.md`.
- Confidence is the MAX over paths that fired — numerics alone can
  carry a spec even when direction / motion are silent.
- Unanchored signals (no `ref` in any chunk) are dropped at build
  time so the spec never reaches render with a fabricated value.
- Thin evidence still falls through the W-13 text downgrade rung.

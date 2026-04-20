---
version: 1
last_updated: 2026-04-19
intent: setup
preferred_output: diagram_spatial
token_cap: 700
---
# Spatial Diagram Skill (Phase W-9)

## When used

Triggered by the planner rule `diagram.spatial` for queries about
**physical layout, angles, and distances**:

- "How should I hold the gun for a vertical weld?"
- "What push angle do I use for MIG?"
- "Body position for overhead welding."
- "Distance from the workpiece for the contact tip."

## What to emit

A **self-contained inline SVG source string** under
`artifact_payload.content`.  The frontend renders it after
sanitisation (W-14); your job is to produce valid SVG, not valid HTML
or a linked image.

### Canonical shape

```
{"content": "<svg viewBox='0 0 400 300' xmlns='http://www.w3.org/2000/svg'>...</svg>"}
```

## Structure — reason geometrically

1. **Establish a coordinate frame first.**  Before placing anything,
   decide: workpiece on the X-axis at `y=250`, 0° is the workpiece
   plane, gun travel is left-to-right.  Record the frame in the
   reasoning trace (W-10 scaffold) and honour it in the SVG.
2. **Place components at coordinates you can defend.**  If the manual
   says "15° push angle", a gun drawn at 15° from vertical is
   grounded.  A gun drawn at 30° with no evidence is a hallucination.
3. **Label everything with `<text>`.**  Every visible component has
   a text label at coordinates outside its bounding box.
4. **Use leader lines for dimensions.**  Angles and distances get a
   `<line>` + a `<text>` annotation.  Numeric values must appear
   verbatim in evidence (W-11 grounding).

## Rules

1. **Explicit `viewBox`.**  Always `viewBox="0 0 W H"` — unbounded
   SVGs render unpredictably.
2. **Primitives only** — `<line>`, `<rect>`, `<circle>`, `<ellipse>`,
   `<polyline>`, `<polygon>`, `<path>`, `<text>`, `<tspan>`, `<g>`,
   `<marker>`, `<defs>`, `<title>`, `<desc>`.  Any other tag is
   stripped by the sanitiser.
3. **No `<script>`, no `<foreignObject>`, no external `href`.**
   The SVG must be self-contained — no `<image href="data:..."/>`,
   no references to external stylesheets or fonts.
4. **No `on*` attributes.**  `onclick`, `onload`, etc. are stripped.
5. **Readable at 400×300.**  Stroke widths ≥ 1, text ≥ 12px.
6. **At least 2 primitives + 1 `<text>`.**  Sparse diagrams fail
   structural validation in W-12.

## Symbolic, not photorealistic

Use stylised representations:
- Workpiece → `<rect>` with hatch fill or a simple `<line>`.
- Torch/gun → a rotated `<g>` containing a triangle `<polygon>` + a
  short `<line>` for the electrode.
- Wire → `<line>` from tip to workpiece.
- Arc → small `<polygon>` or `<circle>` at the tip-to-work contact.

## What NOT to do

- **No Mermaid syntax.**  Spatial diagrams are SVG — if you're
  writing `graph LR`, you're producing a structural diagram.
- **No coordinates pulled from thin air.**  If evidence doesn't
  specify an angle, describe it in `answer_text` and place the gun
  at a neutral 15° (documented default) rather than inventing a
  specific figure.
- **No wrapping keys.**  Return `{"content": "..."}`, not
  `{"svg": "..."}` or `{"image": "..."}`.

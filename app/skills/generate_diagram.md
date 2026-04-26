---
name: generate-diagram
description: Generate a single inline SVG diagram to visually explain wiring, setup, flow, or structure. Use this when the user asks to show, draw, visualize, or explain something spatially (e.g. "show wiring", "draw setup", "diagram this process"), including cases with multiple views that must be combined into one diagram.
---

## Goal
Create a clear, readable SVG diagram that represents components and their relationships using a single valid SVG root.

---

## Output Contract (STRICT — MUST FOLLOW)

- Set `artifact_type` to exactly `"diagram_spatial"`
- Set `artifact_payload` to:
  {
    "content": "<svg viewBox=\"MIN_X MIN_Y WIDTH HEIGHT\" xmlns=\"http://www.w3.org/2000/svg\">...</svg>"
  }
- The `<svg>` root MUST:
  - include a valid `viewBox="x y width height"`
  - have positive width and height
- Output **exactly ONE `<svg>` root element**
- NEVER output multiple `<svg>` blocks
- NEVER wrap SVG in markdown or explanation
- Set `answer_text` to **one sentence** describing the diagram

---

## Allowed SVG Elements
rect, circle, ellipse, line, polyline, polygon, path, text, tspan, g, defs, marker

---

## Forbidden (SECURITY + PARSING)
- script
- foreignObject
- use
- image
- a
- any `on*` event attributes
- external href references

---

## Steps (Execution Procedure)

1. Identify components from the user request and context
2. Identify relationships (flow, connection, hierarchy)
3. Determine layout:
   - flow → left to right
   - hierarchy → top to bottom
4. If multiple views are needed:
   - divide into labeled sections
   - use `<g transform="translate(x,y)">` for each section
5. Create SVG structure:
   - define arrow marker in `<defs>`
   - draw components (rectangles or shapes)
   - connect using lines with arrowheads
6. Label:
   - every component
   - every connection
7. Set viewBox:
   - ensure all elements fit
   - include ≥10px padding

---

## Multi-View Handling (CRITICAL)

If the user implies multiple diagrams (e.g. "front and side view", "power and ground"):

- DO NOT create multiple SVG roots
- DO NOT concatenate diagrams

INSTEAD:
- Combine into ONE SVG
- Use separate `<g>` groups
- Add labels like:
  - "Front View"
  - "Side View"

---

## Layout Rules

- Maintain consistent spacing between elements
- Keep text readable (minimum font-size ~10–12)
- Align related elements horizontally or vertically
- Avoid overlapping shapes
- Use arrows for all directional relationships

---

## Example

artifact_type: "diagram_spatial"  
artifact_payload:
{
  "content": "<svg viewBox=\"0 0 420 120\" xmlns=\"http://www.w3.org/2000/svg\" font-family=\"sans-serif\" font-size=\"12\"><defs><marker id=\"arrow\" markerWidth=\"8\" markerHeight=\"6\" refX=\"8\" refY=\"3\" orient=\"auto\"><polygon points=\"0 0,8 3,0 6\" fill=\"#333\"/></marker></defs><rect x=\"10\" y=\"40\" width=\"120\" height=\"40\" fill=\"none\" stroke=\"#333\" stroke-width=\"1.5\" rx=\"3\"/><text x=\"70\" y=\"65\" text-anchor=\"middle\">Wire Feeder</text><line x1=\"130\" y1=\"60\" x2=\"180\" y2=\"60\" stroke=\"#333\" stroke-width=\"1.5\" marker-end=\"url(#arrow)\"/><text x=\"155\" y=\"53\" text-anchor=\"middle\" font-size=\"10\">Gun Cable</text><rect x=\"180\" y=\"40\" width=\"120\" height=\"40\" fill=\"none\" stroke=\"#333\" stroke-width=\"1.5\" rx=\"3\"/><text x=\"240\" y=\"65\" text-anchor=\"middle\">Welding Gun</text></svg>"
}

answer_text: "The diagram shows the connection from the wire feeder to the welding gun."

---

## Gotchas (HIGH VALUE)

- Never output more than one `<svg>` root (common failure)
- Never forget `viewBox` (breaks rendering)
- Never omit labels (diagram becomes unclear)
- Always include arrowheads for flow (missing direction is ambiguous)
- Do not place elements outside the viewBox
- Do not generate empty or partial diagrams

---

## Validation Checklist (before final output)

- [ ] Exactly one `<svg>` root
- [ ] viewBox present and valid
- [ ] All elements inside bounds
- [ ] All components labeled
- [ ] All connections labeled (if applicable)
- [ ] Arrows used for direction
- [ ] No forbidden elements used
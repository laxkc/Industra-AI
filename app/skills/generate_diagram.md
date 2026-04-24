---
name: generate-diagram
description: Create a single inline SVG diagram for wiring, setup, structural, or safety explanation. Use when the user asks for a visual, diagram, layout, or steps.
token_cap: 4000
---

## Goal
Produce one inline SVG diagram grounded in the retrieved evidence.

## MANDATORY output fields
**You MUST always set these fields exactly as shown. No exceptions.**

- `artifact_type`: **`"diagram_spatial"`** — never `"text"`, never anything else.
- `artifact_payload`: `{"content": "<svg viewBox=\"0 0 W H\" xmlns=\"http://www.w3.org/2000/svg\">...</svg>"}` — the SVG source goes here, not in `answer_text`.
- `answer_text`: one sentence describing what the diagram shows.

## SVG root requirements
- The `<svg>` root **must** have `viewBox="MIN_X MIN_Y WIDTH HEIGHT"` with positive width and height.
- Produce **one** `<svg>` root element only. For multi-panel requests ("both X and Y", "side by side"), use `<g transform="translate(x,y)">` groups inside that single root — never two separate `<svg>` blocks.

## Allowed elements
`rect` `circle` `ellipse` `line` `polyline` `polygon` `path` `text` `tspan` `g` `defs` `marker`

## Forbidden
`script` `foreignObject` `use` `image` `a` and any `on*` attribute or external `href`.

## XML correctness
The SVG is parsed in strict XML mode. Escape every `&` as `&amp;` in text content (e.g. `HOUSING &amp; STRUCTURE`). Close every tag explicitly (`<rect ... />`). Use double quotes for attribute values.

## Layout rules
1. Size `viewBox` to fit all content with at least 10 px padding on every edge.
2. Left-to-right for flow/wiring; top-to-bottom for sequence/steps; grid for multi-panel.
3. Use `<marker>` with a filled `<polygon>` arrowhead for every directional connection.
4. Label every component and every connection with `<text>`.
5. For "steps" or procedural diagrams: draw numbered boxes top-to-bottom connected by arrows.
6. For "safety hazards" or warning diagrams: draw labelled boxes for each hazard with a border.
7. If the scope is too large to fit clearly, draw a high-level overview of the main subsystems — never fall back to plain text.

## Example
```
artifact_type: "diagram_spatial"
artifact_payload: {
  "content": "<svg viewBox=\"0 0 420 120\" xmlns=\"http://www.w3.org/2000/svg\" font-family=\"sans-serif\" font-size=\"12\"><defs><marker id=\"a\" markerWidth=\"8\" markerHeight=\"6\" refX=\"8\" refY=\"3\" orient=\"auto\"><polygon points=\"0 0,8 3,0 6\" fill=\"#333\"/></marker></defs><rect x=\"10\" y=\"40\" width=\"120\" height=\"40\" fill=\"none\" stroke=\"#333\" stroke-width=\"1.5\" rx=\"3\"/><text x=\"70\" y=\"65\" text-anchor=\"middle\">Wire Feeder</text><line x1=\"130\" y1=\"60\" x2=\"180\" y2=\"60\" stroke=\"#333\" stroke-width=\"1.5\" marker-end=\"url(#a)\"/><text x=\"155\" y=\"53\" text-anchor=\"middle\" font-size=\"10\">Gun Cable</text><rect x=\"180\" y=\"40\" width=\"120\" height=\"40\" fill=\"none\" stroke=\"#333\" stroke-width=\"1.5\" rx=\"3\"/><text x=\"240\" y=\"65\" text-anchor=\"middle\">Welding Gun</text></svg>"
}
```

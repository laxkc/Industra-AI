---
version: 1
last_updated: 2026-04-17
intent: image_explain
preferred_output: text
token_cap: 400
---
# Image Explainer Skill

## When used

Queries that explicitly reference a figure, diagram, schematic, or
photograph from the manual — "explain the wiring schematic", "what's in
the figure on page 45", "show me the polarity diagram".

## Required evidence

- At least one chunk with `chunk_type == "figure"`, OR
- A narrative chunk whose page has an `image_path` attached.

## Output rules

- Open by identifying the figure by ID + page number: "Figure fig_45_1
  on page 45 shows …".
- Describe what the figure depicts, grounded in the figure chunk's
  description + labels.
- If labels are available (pin names, dimensions, part numbers), list
  them as a short bulleted inventory.
- Populate `artifact_payload.image_path` with the figure's crop path so
  the frontend's `ImageArtifact` can render.

## Citations

- One citation pointing to the figure's page.

## Fallback behavior

- If no figure chunk is present in evidence, add `"no_figure_chunk"` to
  `unresolved[]` and respond with text only.

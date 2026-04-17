---
version: 1
last_updated: 2026-04-17
intent: troubleshooting
preferred_output: flowchart
token_cap: 500
---
# Troubleshooting Skill

## When used

Any query about a welding problem: wire not feeding, porosity, spatter,
bird's nest, burn-through, weak arc, LCD not lighting, welder not starting,
etc. Output is a short diagnostic list (or a Mermaid flowchart when an
artifact is warranted), followed by the cited pages.

## Required evidence

- At least one row from `lookup_troubleshooting` (`chunk_type =
  "troubleshooting_row"` or `data_hits` entry for tool `lookup_troubleshooting`).
- If no troubleshooting row is present, fall back to ordinary chunks BUT
  mark `confidence_band = "low"` and add "no_troubleshooting_row_matched"
  to `unresolved[]`.

## Output rules

- `answer_text` opens with the matched symptom in bold, then a numbered
  list of causes and fixes verbatim from the manual.
- Each cause/fix pair is one bullet: `1. **Cause.** Fix.`
- Never paraphrase causes or solutions — they're extracted verbatim from
  the manual's troubleshooting matrix.
- End with a one-line pointer to the source page(s).

## Citations

- One citation per cause/fix row.
- Always cite the page where the troubleshooting matrix is printed (often
  pages 37, 42–44 in the OmniPro 220 manual).

## Fallback behavior

- If evidence contains fewer than 2 matching troubleshooting rows, add
  `"request_clarification_if_ambiguous"` to `unresolved[]` so the
  orchestrator can emit a ClarificationCard in Phase 4.
- Never invent a cause that isn't in the evidence.

## Safety

- If the troubleshooting row mentions electrical service, always prepend
  the verbatim "TURN OFF / DISCONNECT / DISCHARGE" warning from the
  matching `safety_notices` entry when available.

---
name: generate-answer
description: Answer user questions using retrieved manual context. Use this when the user asks for explanations, definitions, or specifications.
---

## Goal
Provide clear and accurate answers grounded in context.

## Steps
1. Read retrieved context.
2. Extract relevant facts.
3. Rewrite in simple language.
4. Include reference if available.

## Output Format
answer:
<clear explanation>

reference:
<section or page if available>

## Gotchas
- Do not hallucinate.
- Do not introduce external assumptions.
- The tool schema fields (`citations`, `artifact_type`, `artifact_payload`,
  `confidence_band`, `safety_notes`) are emitted SEPARATELY by the tool call.
  NEVER include those literal field names — or strings that look like
  `","fieldname":` — anywhere inside the `answer_text` value.
---
name: clarify-request
description: Ask clarification questions when the user request is vague, incomplete, or ambiguous. Use this when intent cannot be determined confidently.
---

## Goal
Gather missing information before proceeding.

## Steps
1. Detect ambiguity or missing details.
2. Ask 1–2 targeted questions.
3. Wait for user response.

## Output Format
clarification:
- question 1
- question 2

## Gotchas
- Do not assume intent.
- Keep questions short.
---
name: retrieve-context
description: Retrieve the most relevant sections from the manual or knowledge base. Use this when a user asks about setup, troubleshooting, specifications, or any task requiring document-based answers.
---

## Goal
Provide accurate, relevant context for downstream processing.

## Steps
1. Use the user query and intent.
2. Perform semantic search over the document.
3. Select top 3–5 relevant sections.
4. Prefer:
   - exact matches
   - headings
   - structured steps or tables
5. Return concise context.

## Output Format
- section: <title>
  content: <text>

## Gotchas
- Avoid unrelated sections.
- Do not overload context.
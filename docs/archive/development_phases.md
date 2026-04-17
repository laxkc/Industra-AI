# Development Phases: Multimodal Hybrid RAG (Claude-Based)

## Overview

This document breaks the system into development phases so implementation can proceed in a controlled, testable order.

The phase ordering is intentional:

- Early phases focus on data correctness.
- Middle phases focus on retrieval accuracy.
- Final phases focus on Claude reasoning quality and system performance.

This approach keeps the system:

- Accurate
- Debuggable
- Scalable
- Production-ready

## Phase 0: Problem Definition and Evaluation Setup

### Objective

Define what correct system behavior means before building.

### Tasks

- Define supported query types:
  - factual lookup
  - procedural steps
  - diagram-based questions
- Create an evaluation dataset with 50-100 questions from the PDF.
- For each evaluation example, include:
  - correct answer
  - source section and page
  - modality: text, image, or mixed

### Deliverables

- QA dataset in JSON or CSV
- Evaluation guidelines

### Validation

- Review the dataset manually.
- Confirm every answer maps to the exact source.

## Phase 1: PDF Ingestion (Page-Level Parsing)

### Objective

Extract structured data from each page.

### Tasks

- Split the PDF into pages.
- Extract:
  - raw text using a PDF parser
  - page image
- Use Claude to extract:
  - section title
  - steps
  - figures, including description and labels

### Deliverables

Per-page structured output:

```json
{
  "page": 12,
  "text": "...",
  "section_title": "Polarity Setup",
  "steps": [],
  "figures": []
}
```

### Validation

- Randomly inspect 10-15 pages.
- Verify:
  - correct section titles
  - correct step extraction
  - correct figure descriptions

## Phase 2: Section Reconstruction

### Objective

Merge pages into logical sections.

### Tasks

- Group pages based on:
  - same section title
  - continuation signals
- Build section objects.

### Deliverables

```json
{
  "section_id": "sec_05",
  "title": "Polarity Setup",
  "pages": [12, 13, 14],
  "text": "merged content"
}
```

### Validation

- Verify sections align with the actual document.
- Check:
  - no section is split incorrectly
  - no unrelated pages are merged

## Phase 3: Chunking and Data Structuring

### Objective

Prepare data for retrieval.

### Tasks

- Split sections into chunks of 300-800 tokens.
- Link:
  - chunks to sections
  - images to sections
- Generate embeddings using an external provider.

### Deliverables

```json
{
  "chunk_id": "c1",
  "section_id": "sec_05",
  "text": "...",
  "embedding": []
}
```

### Validation

- Inspect chunk boundaries.
- Ensure:
  - no broken sentences
  - no split steps
  - meaningful standalone chunks

## Phase 4: Storage Layer

### Objective

Persist structured data.

### Tasks

- Design a PostgreSQL schema for:
  - documents
  - sections
  - chunks
  - images
- Store:
  - metadata
  - relationships
- Store images in object storage such as S3.

### Deliverables

- Database schema
- Populated sample dataset

### Validation

- Query the database to:
  - retrieve a section by chunk
  - retrieve images by section

## Phase 5: Retrieval System (Hybrid)

### Objective

Enable accurate search.

### Tasks

- Implement:
  - lexical search using BM25 or equivalent
  - semantic search using a vector database
  - hybrid result merging

### Deliverables

Retrieval API:

```json
{
  "query": "polarity setup",
  "results": ["chunk_123", "chunk_124"]
}
```

### Validation

- Measure `Recall@k`.
- Confirm the correct chunk appears in the top results.

## Phase 6: Context Builder

### Objective

Prepare input for Claude.

### Tasks

- Assemble:
  - top chunks
  - section summary
  - related images
- Limit context size.

### Deliverables

- Question
- Top chunks
- Image descriptions
- References

### Validation

- Manually inspect:
  - context relevance
  - absence of unrelated data

## Phase 7: Claude Integration (Answer Generation)

### Objective

Generate grounded answers.

### Tasks

- Send context to Claude.
- Enforce:
  - answer from context only
  - include references

### Deliverables

- Answer API

### Validation

- Compare answers with ground truth.
- Check:
  - correctness
  - grounding, with no hallucination

## Phase 8: Multimodal Enhancement

### Objective

Integrate images into reasoning.

### Tasks

- Include:
  - image descriptions
  - image references or actual images
- Ensure Claude uses diagrams when relevant.

### Deliverables

- Multimodal responses

### Validation

- Test image-based questions.
- Confirm:
  - the correct diagram is referenced
  - the answer uses visual context

## Phase 9: Evaluation and Testing

### Objective

Measure system performance.

### Tasks

Run the evaluation pipeline across:

- Retrieval:
  - `Recall@k`
- Answer quality:
  - Exact Match (EM)
  - F1 Score
- Grounding:
  - percentage of answers supported by context

### Deliverables

- Evaluation report

### Validation

- Compare baseline and improved versions.

## Phase 10: Optimization and Scaling

### Objective

Improve performance and efficiency.

### Tasks

- Optimize:
  - chunk size
  - retrieval top-k
- Add, if needed:
  - reranking
  - caching
- Reduce:
  - latency
  - cost

### Deliverables

- Optimized system

### Validation

- Improved metrics
- Stable response time

## Final Development Flow

1. Phase 0: Define problem and dataset
2. Phase 1: Parse pages
3. Phase 2: Build sections
4. Phase 3: Chunk and embed
5. Phase 4: Store data
6. Phase 5: Build retrieval
7. Phase 6: Build context
8. Phase 7: Generate Claude answers
9. Phase 8: Add image-aware reasoning
10. Phase 9: Evaluate
11. Phase 10: Optimize

## Final Summary

The system should be built in phases where:

- Early phases focus on data correctness.
- Middle phases focus on retrieval accuracy.
- Final phases focus on Claude reasoning and performance.

This sequencing reduces debugging cost, improves evaluation quality, and makes the system easier to scale into production.

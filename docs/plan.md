# Final Specification: Multimodal Hybrid RAG System (Claude-Based, BGE-M3)

## 1. Problem Definition

Users interact with complex technical PDF manuals containing:

- Procedural text
- Diagrams and schematics
- Tables and specifications

Answers to real-world questions are often:

- Distributed across multiple pages
- Partially in text and partially in images
- Dependent on correct interpretation of both

### Objective

Design a system that:

- Extracts structured knowledge from PDFs
- Retrieves relevant text and image context
- Generates accurate, grounded answers
- Includes references and visual support when needed

## 2. System Scope

### In Scope (v1)

- Single PDF ingestion
- Text and image extraction
- Section reconstruction
- Chunking and embedding using BGE-M3
- Hybrid retrieval:
  - lexical
  - semantic
  - image metadata
- Claude-based answer generation
- Image surfacing in responses
- Evaluation framework

### Out of Scope (v1)

- Multi-document reasoning
- Voice interaction
- Interactive tools such as calculators or generated diagrams
- Cloud deployment

### Scope Notes

- Single PDF ingestion means v1 supports one PDF per processing run and does not include multi-document reasoning.
- The system is local-first for v1.

## 3. System Architecture

### Layered Architecture

```text
Frontend (Next.js)
        ↓
FastAPI Backend
        ↓
-------------------------
Query Pipeline (Realtime)
-------------------------
        ↑
-------------------------
Indexing Pipeline
-------------------------
        ↑
-------------------------
Ingestion Pipeline
-------------------------
```

## 4. End-to-End Flow

### 4.1 Ingestion Pipeline (Offline)

```text
PDF Upload
-> Text extraction (pdfplumber)
-> Image extraction (PyMuPDF)
-> Claude page parsing (structured output)
-> Section reconstruction
-> Chunking (300–800 tokens)
-> Embedding generation (BGE-M3)
-> Storage:
   - PostgreSQL (metadata)
   - Vector index (FAISS preferred / Weaviate local alternative)
   - Local filesystem (images)
```

### 4.2 Query Pipeline (Realtime)

```text
User Query
-> Lexical search (PostgreSQL FTS)
-> Semantic search (BGE-M3 vector index)
-> Image metadata retrieval
-> Merge + rerank (RRF)
-> Context assembly
-> Claude reasoning
-> Response (answer + references + images)
```

## 5. Data Model

### Document

```json
{
  "doc_id": "doc_001",
  "file_path": "/docs/manual.pdf",
  "created_at": "timestamp"
}
```

### Section

```json
{
  "section_id": "sec_01",
  "doc_id": "doc_001",
  "title": "Polarity Setup",
  "pages": [12, 13, 14],
  "text": "merged section content"
}
```

### Chunk

```json
{
  "chunk_id": "chunk_101",
  "section_id": "sec_01",
  "text": "procedure text...",
  "page_range": [12],
  "token_count": 450,
  "embedding": []
}
```

### Image

```json
{
  "image_id": "img_12",
  "section_id": "sec_01",
  "page": 12,
  "path": "/images/img_12.png",
  "description": "Diagram showing DCEN polarity setup",
  "labels": ["electrode", "ground", "negative"]
}
```

## 6. Ingestion and Structuring

### 6.1 Page Parsing (Claude)

Input:

- Raw page text
- Page image

Output:

```json
{
  "page": 12,
  "section_title": "Polarity Setup",
  "is_new_section": true,
  "continues": false,
  "steps": ["..."],
  "figures": [
    {
      "figure_id": "fig_12",
      "description": "...",
      "labels": ["..."]
    }
  ]
}
```

### 6.2 Section Reconstruction

Deterministic rules:

- Same section title -> merge
- `continues = true` -> merge
- Step continuity -> merge
- New title -> new section

Edge case:

- Section starts mid-page -> handled via parsing flags

### 6.3 Chunking Strategy

Constraints:

- Size: `300–800` tokens
- Overlap: `50` tokens
- Do not split:
  - step sequences
  - bullet lists
  - diagram explanations

Each chunk must:

- Be independently understandable
- Retain section and page references

## 7. Embeddings (BGE-M3)

### Model

Use `BGE-M3` (BAAI General Embedding Model).

### Key Capabilities

- Multilingual support
- Dense, sparse, and multi-vector support
- Strong performance on retrieval tasks

### Implementation Options

- Option A (recommended local): use HuggingFace `BAAI/bge-m3`
- Run locally with CPU or GPU
- Store vectors in:
  - `FAISS` (preferred)
  - `Weaviate` local instance (acceptable alternative)

### Embedding Strategy

For each chunk:

- Generate a dense embedding
- Optionally store sparse representation for hybrid scoring

For queries:

- Embed the query using the same model
- Perform vector similarity search

## 8. Retrieval System

### 8.1 Hybrid Retrieval Components

#### 1. Lexical Search

- PostgreSQL Full-Text Search
- Handles:
  - exact terms
  - numeric values
  - acronyms

#### 2. Semantic Search

- BGE-M3 embeddings
- Vector similarity search

#### 3. Image Retrieval

Based on:

- Description text
- Labels
- Linked sections and chunks

### 8.2 Merge Strategy

Use Reciprocal Rank Fusion (RRF).

```text
score = Σ (1 / (k + rank))
```

RRF is used to:

- Combine lexical, semantic, and image candidates
- Deduplicate results

### 8.3 Failure Handling

| Failure | Mitigation |
| --- | --- |
| acronym mismatch | lexical search |
| paraphrase mismatch | semantic search |
| image-only info | metadata indexing |
| low recall | increase top-k |

## 9. Context Assembly

### Rules

- Select top-k chunks (`5–10`)
- Deduplicate chunks from the same section
- Include:
  - section title
  - page range
- Attach image descriptions when relevant
- Sort by page order, not rank

### Token Budget Strategy

Priority:

- Top chunks (full)
- Remaining chunks (summarized)
- Image descriptions retained if relevant

## 10. Multimodal Design

### Principle

Images are treated as first-class knowledge sources.

### Representation

Each image must include:

- Description
- Labels
- Section linkage

### When to Surface Images

- Wiring and setup queries
- Diagram-based questions
- Cases where retrieved context includes image references

### Risk Mitigation

| Risk | Solution |
| --- | --- |
| wrong image | enforce section and page linkage |
| missing info | index descriptions and labels |
| weak retrieval | improve description quality |

## 11. Claude Integration

### Mode 1: Ingestion

- Structured extraction
- Strict JSON output

### Mode 2: Query Answering

Prompt structure:

```text
SYSTEM:
Answer only from provided context.

CONTEXT:
[Section | Pages]
...
[Image | description | labels]

QUESTION:
...
```

### Grounding Rules

- No external knowledge
- Must include references
- If information is missing, explicitly state that it is missing

## 12. Evaluation Framework

### Dataset

Create `50–100` questions:

```json
{
  "question": "...",
  "answer": "...",
  "section": "...",
  "pages": [12],
  "modality": "text | image | mixed"
}
```

### Metrics

#### Retrieval

- `Recall@5 >= 80%`

#### Answer Quality

- `Exact Match >= 60%`
- `F1 >= 75%`

#### Grounding

- `>= 95%` traceable answers

## 13. Development Plan

- Phase 0: Evaluation dataset
- Phase 1: Ingestion
  - PDF -> structured pages and images
- Phase 2: Section reconstruction
- Phase 3: Chunking and embeddings (BGE-M3)
- Phase 4: Storage layer
- Phase 5: Retrieval system
- Phase 6: Context builder
- Phase 7: Claude integration
- Phase 8: Multimodal enhancement
- Phase 9: Evaluation
- Phase 10: Optimization
  - reranking tuning
  - latency reduction
  - caching

## 14. Risks and Mitigations

### Parsing Failures

- Mitigation: fallback to image-based extraction

### Section Errors

- Mitigation: combine deterministic rules and LLM signals

### Chunking Errors

- Mitigation: enforce strict boundaries

### Retrieval Errors

- Mitigation: hybrid search

### Hallucination

- Mitigation: strict grounding rules

## 15. Minimal Viable System

Includes:

- PDF ingestion
- Chunking
- BGE-M3 embeddings
- Hybrid retrieval
- Image extraction
- Image metadata linkage
- Image surfacing when relevant
- Claude answers
- References

Excludes:

- Async processing

## 16. Final Summary

This system:

- Reconstructs document structure
- Performs hybrid retrieval using BGE-M3
- Integrates text and image understanding
- Generates grounded answers using Claude

### Core Property

It is not a simple RAG system.

It is a structured multimodal document reasoning system designed for high-accuracy technical question answering.

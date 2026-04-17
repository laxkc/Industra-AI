# Multimodal Hybrid RAG System Specification (Claude-Based)

## 1. Objective

Design and implement a system that:

- Ingests PDF documents (40–50 pages or larger)
- Extracts and structures text, images, and procedural content
- Handles sections spanning multiple pages
- Supports accurate question answering
- Uses Claude for:
  - Document understanding
  - Multimodal reasoning
  - Answer generation

---

## 2. Design Principles

### Structure by Meaning, Not by Page
- Pages are technical units; sections are semantic units

### Separate Retrieval from Reasoning
- Retrieval selects relevant evidence
- Claude performs reasoning on selected evidence

### Treat Images as First-Class Data
- Diagrams and figures are part of the knowledge

### Maintain Traceability
- Every answer must map back to source pages and sections

---

## 3. System Overview

### High-Level Flow

```mermaid
flowchart TD
    A[PDF Upload]
    B["Parsing (Page-level, Multimodal)"]
    C[Section Reconstruction]
    D[Chunking + Image Linking]
    E["Indexing (Hybrid Retrieval)"]
    F[User Query]
    G["Retrieval (Text + Semantic + Visual)"]
    H[Context Assembly]
    I["Claude (Reasoning + Answer)"]
    J["Response (Answer + References + Images)"]

    A --> B
    B --> C
    C --> D
    D --> E
    E --> F
    F --> G
    G --> H
    H --> I
    I --> J
```

---

## 4. Ingestion Pipeline

### 4.1 Input

- PDF file

May contain:
- Multi-page sections
- Diagrams and labeled figures
- Procedural steps
- Tables

---

## Final Summary

- Section-level understanding → correctness
- Chunk-level retrieval → efficiency
- Image integration → completeness
- Claude → reasoning + answers
# Multimodal Hybrid RAG System Specification (Claude-Based)

## 1. Objective

Design and implement a system that:

- Ingests PDF documents (40–50 pages or larger)
- Extracts and structures text, images, and procedural content
- Handles sections spanning multiple pages
- Supports accurate question answering
- Uses Claude for:
  - Document understanding
  - Multimodal reasoning
  - Answer generation

---

## 2. Design Principles

### Structure by Meaning, Not by Page
- Pages are technical units; sections are semantic units.

### Separate Retrieval from Reasoning
- Retrieval selects relevant evidence
- Claude performs reasoning on selected evidence

### Treat Images as First-Class Data
- Diagrams and figures are part of the knowledge

### Maintain Traceability
- Every answer must map back to source page(s) and section(s)

---

## 3. System Overview

### High-Level Flow

```mermaid
flowchart TD
    A[PDF Upload]
    B["Parsing (Page-level, Multimodal)"]
    C[Section Reconstruction]
    D[Chunking + Image Linking]
    E["Indexing (Hybrid Retrieval)"]
    F[User Query]
    G["Retrieval (Text + Semantic + Visual)"]
    H[Context Assembly]
    I["Claude (Reasoning + Answer)"]
    J["Response (Answer + References + Images)"s]

    A --> B
    B --> C
    C --> D
    D --> E
    E --> F
    F --> G
    G --> H
    H --> I
    I --> J
```

---

## 4. Ingestion Pipeline

### 4.1 Input

- PDF file

May contain:
- Multi-page sections
- Diagrams and labeled figures
- Procedural steps
- Tables

---

### 4.2 Page-Level Parsing

Each page is processed independently using:

- PDF parser (raw text)
- Claude (structure + visual understanding)

#### Required Extraction per Page

```json
{
  "page_number": 12,
  "text": "Raw extracted text...",
  "section_title": "Polarity Setup",
  "has_new_section": true,
  "continues_previous_section": false,
  "steps": [
    "Connect electrode to negative terminal",
    "Set machine to DCEN"
  ],
  "figures": [
    {
      "figure_id": "fig_12",
      "description": "Diagram showing polarity connections",
      "labels": ["electrode", "ground", "negative terminal"]
    }
  ]
}
```

---

### 4.3 Section Reconstruction

Pages are merged into logical sections.

#### Rules

- If has_new_section = true → start a new section
- If continues_previous_section = true → append
- If step numbering continues → merge pages
- If no new heading → assume continuation

#### Example

```json
{
  "section_id": "sec_05",
  "title": "Polarity Setup",
  "pages": [12, 13, 14],
  "text": "Merged content from all pages"
}
```

---

### 4.4 Chunking

Sections are split into smaller retrieval units.

#### Rules

- Size: approximately 300–800 tokens
- Preserve semantic boundaries

#### Example

```json
{
  "chunk_id": "chunk_123",
  "section_id": "sec_05",
  "text": "Connect electrode to negative terminal",
  "page_range": [12]
}
```

---

### 4.5 Image Processing

```json
{
  "image_id": "img_12",
  "section_id": "sec_05",
  "page": 12,
  "image_path": "...",
  "description": "Diagram showing DCEN polarity setup",
  "labels": ["electrode", "ground"]
}
```

Images must be linked to:
- Section
- Page
- Related chunks

---

## 5. Data Model

### Document

```json
{
  "doc_id": "doc_001",
  "title": "Welding Manual"
}
```

### Section

```json
{
  "section_id": "sec_05",
  "doc_id": "doc_001",
  "title": "Polarity Setup",
  "pages": [12, 13, 14],
  "text": "Merged section content"
}
```

### Chunk

```json
{
  "chunk_id": "chunk_123",
  "section_id": "sec_05",
  "text": "Connect electrode to negative terminal",
  "embedding": []
}
```

### Image

```json
{
  "image_id": "img_12",
  "section_id": "sec_05",
  "page": 12,
  "image_path": "...",
  "description": "Diagram showing polarity setup"
}
```

---

## 6. Retrieval System

### Hybrid Retrieval

1. Lexical search
2. Semantic search
3. Merge results

Output:
- Top chunks
- Sections
- Images

---

## 7. Context Assembly

Include:
- Relevant chunks
- Image descriptions
- References

---

## 8. Claude Processing

- Interpret text + images
- Combine across chunks
- Generate grounded answers

---

## 9. Output Format

Example:

Answer:
To set polarity for flux core welding, connect electrode to negative terminal.

Reference:
Section: Polarity Setup
Pages: 12–14

---

## 10. Validation Strategy

- Ground truth Q&A set
- Metrics: Recall@k, EM, F1
- Ablation testing

---

## 11. Constraints

### Required
- Section-based structure
- Image linkage
- Hybrid retrieval

### Prohibited
- Sending full PDF
- Ignoring diagrams

---

## 12. Minimal Implementation Scope

1. Parse pages
2. Build sections
3. Chunk data
4. Store + retrieve
5. Answer with Claude

---

## Final Summary

- Section-level understanding → correctness
- Chunk-level retrieval → efficiency
- Image integration → completeness
- Claude → reasoning + answers

# Multimodal Hybrid RAG System (Claude + BGE-M3)

---

## Overview

This document tracks development progress across all phases of the system:

- Status values:
  - `[ ]` Not Started
  - `[~]` In Progress
  - `[x]` Completed
- Each phase must be validated before moving forward.
- Do not skip phases; dependencies are strict.

---

# Phase 0 — Evaluation Dataset (MANDATORY FIRST)

## Goal

Define ground truth before building system.

## Tasks

### Dataset Creation

- [x] Read full PDF manually
- [x] Identify key sections (procedural, diagrams, tables)
- [x] Create 50-100 real-world questions
- [x] Write exact answers (copy from PDF, no paraphrasing)
- [x] Tag each question:
  - [x] text
  - [x] image
  - [x] mixed

### Data Structure

- [x] Create JSON dataset file
- [x] Ensure schema:
  - [x] question
  - [x] answer
  - [x] section
  - [x] pages
  - [x] modality

### Validation

- [x] Verify every answer maps to exact page
- [x] Remove ambiguous questions
- [x] Ensure coverage:
  - [x] factual
  - [x] procedural
  - [x] diagram-based
  - [x] cross-section

### Exit Criteria

- [x] Dataset complete (50-100 questions)
- [x] All entries validated manually

---

# Phase 1 — PDF Ingestion

## Goal

Extract raw text and images per page.

## Tasks

### File Handling

- [x] Implement PDF upload endpoint (FastAPI)
- [x] Save PDF locally
- [x] Generate `document_id`

### Text Extraction

- [x] Integrate `pdfplumber`
- [x] Extract text per page
- [x] Store `page_text`

### Image Extraction

- [x] Integrate `PyMuPDF`
- [x] Extract:
  - [x] embedded images
  - [x] page screenshots (fallback)
- [x] Save images to local storage

### Data Output

- [x] Create page-level structure:
  - [x] `page_number`
  - [x] `raw_text`
  - [x] `image_paths`

### Validation

- [x] Check 10+ pages manually
- [x] Confirm:
  - [x] text is readable
  - [x] no missing pages
  - [x] images are correctly saved

### Exit Criteria

- [x] All pages extracted correctly
- [x] Images mapped to correct pages

---

# Phase 2 — Page Structuring (Claude)

## Goal

Convert raw pages into structured format.

## Tasks

### Claude Integration

- [x] Create page parsing prompt
- [x] Enforce strict JSON output
- [x] Send:
  - [x] raw text
  - [x] page image

### Extraction Fields

- [x] `section_title`
- [x] `is_new_section`
- [x] `continues_previous`
- [x] `steps` (list)
- [x] `figures` (description + labels)

### Storage

- [x] Store structured page objects

### Validation

- [x] Inspect 10-15 pages
- [x] Verify:
  - [x] correct section titles
  - [x] steps are complete
  - [x] figures detected properly

### Edge Cases

- [x] Mixed content pages (text + diagram)
- [x] Pages without headings
- [x] Pages with multiple sections

### Exit Criteria

- [x] Structured output consistent
- [x] JSON schema always valid

---

# Phase 3 — Section Reconstruction

## Goal

Merge pages into logical sections.

## Tasks

### Merge Logic

- [x] Merge if:
  - [x] same section title
  - [x] `continues_previous = true`
  - [x] step continuity detected

### Edge Handling

- [x] Section starts mid-page
- [x] Duplicate titles
- [x] Broken continuation flags

### Output

- [x] Create section objects:
  - [x] `section_id`
  - [x] `title`
  - [x] `pages`
  - [x] merged text
  - [x] figure references

### Validation

- [x] Compare with manual TOC
- [x] Confirm:
  - [x] no section split incorrectly
  - [x] no unrelated merges

### Exit Criteria

- [x] Sections match manual structure

---

# Phase 4 — Chunking

## Goal

Create retrieval-ready chunks.

## Tasks

### Chunk Rules

- [x] 300-800 tokens
- [x] 50 token overlap
- [x] Do NOT split:
  - [x] steps
  - [x] lists
  - [x] diagram explanations

### Implementation

- [x] Token-aware splitter
- [x] Preserve:
  - [x] `section_id`
  - [x] `page_range`

### Metadata

- [x] Add:
  - [x] `chunk_id`
  - [x] `token_count`
  - [x] `position_index`

### Validation

- [x] Inspect 20 chunks
- [x] Ensure:
  - [x] no broken steps
  - [x] readable standalone
  - [x] logical boundaries

### Exit Criteria

- [x] All chunks valid and consistent

---

# Phase 5 — Embeddings (BGE-M3)

## Goal

Generate embeddings for semantic search.

## Tasks

### Setup

- [x] Install BGE-M3 model
- [x] Load model locally (CPU/GPU)

### Chunk Embeddings

- [x] Generate embeddings for all chunks
- [x] Store embeddings

### Query Embedding

- [x] Implement query embedding function

### Storage

- [x] Integrate Weaviate
- [x] Index all vectors

### Validation

- [x] Test similarity search manually
- [x] Confirm:
  - [x] similar chunks retrieved
  - [x] embeddings consistent

### Exit Criteria

- [x] Vector search working correctly

---

# Phase 6 — Storage Layer

## Goal

Persist structured data and relationships.

## Tasks

### PostgreSQL Schema

- [x] `documents`
- [x] `sections`
- [x] `chunks`
- [x] `images`

### Relationships

- [x] `chunk -> section`
- [x] `section -> images`
- [x] `document -> sections`

### Image Storage

- [x] Save images locally
- [x] Store paths in DB

### Validation

- [x] Query:
  - [x] `chunk -> section`
  - [x] `section -> images`
- [x] Confirm no orphan records

### Exit Criteria

- [x] Data integrity verified

---

# Phase 7 — Retrieval System

## Goal

Implement hybrid retrieval.

## Tasks

### Lexical Search

- [x] PostgreSQL FTS setup
- [x] Query chunk text

### Semantic Search

- [x] FAISS / Weaviate search
- [x] Top-k retrieval

### Image Retrieval

- [x] Search:
  - [x] description
  - [x] labels

### Merge Logic

- [x] Implement RRF
- [x] Deduplicate results

### Validation

- [x] Run sample queries
- [x] Check:
  - [x] relevant chunks appear
  - [x] image-related queries work

### Exit Criteria

- [x] Retrieval returns correct top results

---

# Phase 8 — Context Builder

## Goal

Prepare Claude-ready input.

## Tasks

### Assembly Rules

- [x] Select top-k chunks
- [x] Deduplicate same-section
- [x] Attach image descriptions
- [x] Include references

### Token Control

- [x] Enforce max token limit
- [x] Prioritize:
  - [x] top chunks
  - [x] relevant images

### Ordering

- [x] Sort by page order

### Validation

- [x] Inspect context output
- [x] Ensure:
  - [x] no irrelevant chunks
  - [x] images included when needed

### Exit Criteria

- [x] Context is clean and bounded

---

# Phase 9 — Claude Answering

## Goal

Generate grounded responses.

## Tasks

### Prompt Design

- [x] Strict system prompt
- [x] Context-only answering rule

### API Integration

- [x] Send context + query
- [x] Receive answer

### Output Format

- [x] `answer`
- [x] `references`
- [x] `image_ids`

### Validation

- [x] Run 20+ queries
- [x] Check:
  - [x] correctness
  - [x] no hallucination
  - [x] references included

### Exit Criteria

- [x] Answers are grounded and accurate

---

# Phase 10 — Multimodal Output

## Goal

Display images with answers.

## Tasks

### Backend

- [ ] Return image paths

### Frontend

- [ ] Render images
- [ ] Attach to answers

### Logic

- [ ] Show images only when relevant

### Validation

- [ ] Test diagram questions
- [ ] Confirm:
  - [ ] correct image shown
  - [ ] matches answer

### Exit Criteria

- [ ] Multimodal output working

---

# Phase 11 — Evaluation

## Goal

Measure system performance.

## Tasks

### Retrieval Metrics

- [ ] Recall@5
- [ ] Recall@10

### Answer Metrics

- [ ] Exact Match
- [ ] F1 Score

### Grounding Check

- [ ] Manual review (30+ answers)

### Analysis

- [ ] Identify weak areas:
  - [ ] retrieval
  - [ ] chunking
  - [ ] images

### Exit Criteria

- [ ] Metrics meet targets:
  - [ ] Recall@5 >= 80%
  - [ ] F1 >= 75%
  - [ ] Grounding >= 95%

---

# Phase 12 — Optimization

## Goal

Improve performance and cost.

## Tasks

### Retrieval

- [ ] Tune top-k
- [ ] Improve chunk size

### Reranking

- [ ] Add reranker if needed

### Performance

- [ ] Add caching (Redis)
- [ ] Reduce latency

### Validation

- [ ] Compare metrics before and after

### Exit Criteria

- [ ] Improved accuracy and speed

---

# Final Status

- [ ] System fully implemented
- [ ] Evaluation passed
- [ ] Ready for demo / deployment

---

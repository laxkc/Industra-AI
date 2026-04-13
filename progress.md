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

- [ ] Implement PDF upload endpoint (FastAPI)
- [ ] Save PDF locally
- [ ] Generate `document_id`

### Text Extraction

- [ ] Integrate `pdfplumber`
- [ ] Extract text per page
- [ ] Store `page_text`

### Image Extraction

- [ ] Integrate `PyMuPDF`
- [ ] Extract:
  - [ ] embedded images
  - [ ] page screenshots (fallback)
- [ ] Save images to local storage

### Data Output

- [ ] Create page-level structure:
  - [ ] `page_number`
  - [ ] `raw_text`
  - [ ] `image_paths`

### Validation

- [ ] Check 10+ pages manually
- [ ] Confirm:
  - [ ] text is readable
  - [ ] no missing pages
  - [ ] images are correctly saved

### Exit Criteria

- [ ] All pages extracted correctly
- [ ] Images mapped to correct pages

---

# Phase 2 — Page Structuring (Claude)

## Goal

Convert raw pages into structured format.

## Tasks

### Claude Integration

- [ ] Create page parsing prompt
- [ ] Enforce strict JSON output
- [ ] Send:
  - [ ] raw text
  - [ ] page image

### Extraction Fields

- [ ] `section_title`
- [ ] `is_new_section`
- [ ] `continues_previous`
- [ ] `steps` (list)
- [ ] `figures` (description + labels)

### Storage

- [ ] Store structured page objects

### Validation

- [ ] Inspect 10-15 pages
- [ ] Verify:
  - [ ] correct section titles
  - [ ] steps are complete
  - [ ] figures detected properly

### Edge Cases

- [ ] Mixed content pages (text + diagram)
- [ ] Pages without headings
- [ ] Pages with multiple sections

### Exit Criteria

- [ ] Structured output consistent
- [ ] JSON schema always valid

---

# Phase 3 — Section Reconstruction

## Goal

Merge pages into logical sections.

## Tasks

### Merge Logic

- [ ] Merge if:
  - [ ] same section title
  - [ ] `continues_previous = true`
  - [ ] step continuity detected

### Edge Handling

- [ ] Section starts mid-page
- [ ] Duplicate titles
- [ ] Broken continuation flags

### Output

- [ ] Create section objects:
  - [ ] `section_id`
  - [ ] `title`
  - [ ] `pages`
  - [ ] merged text
  - [ ] figure references

### Validation

- [ ] Compare with manual TOC
- [ ] Confirm:
  - [ ] no section split incorrectly
  - [ ] no unrelated merges

### Exit Criteria

- [ ] Sections match manual structure

---

# Phase 4 — Chunking

## Goal

Create retrieval-ready chunks.

## Tasks

### Chunk Rules

- [ ] 300-800 tokens
- [ ] 50 token overlap
- [ ] Do NOT split:
  - [ ] steps
  - [ ] lists
  - [ ] diagram explanations

### Implementation

- [ ] Token-aware splitter
- [ ] Preserve:
  - [ ] `section_id`
  - [ ] `page_range`

### Metadata

- [ ] Add:
  - [ ] `chunk_id`
  - [ ] `token_count`
  - [ ] `position_index`

### Validation

- [ ] Inspect 20 chunks
- [ ] Ensure:
  - [ ] no broken steps
  - [ ] readable standalone
  - [ ] logical boundaries

### Exit Criteria

- [ ] All chunks valid and consistent

---

# Phase 5 — Embeddings (BGE-M3)

## Goal

Generate embeddings for semantic search.

## Tasks

### Setup

- [ ] Install BGE-M3 model
- [ ] Load model locally (CPU/GPU)

### Chunk Embeddings

- [ ] Generate embeddings for all chunks
- [ ] Store embeddings

### Query Embedding

- [ ] Implement query embedding function

### Storage

- [ ] Integrate FAISS or Weaviate
- [ ] Index all vectors

### Validation

- [ ] Test similarity search manually
- [ ] Confirm:
  - [ ] similar chunks retrieved
  - [ ] embeddings consistent

### Exit Criteria

- [ ] Vector search working correctly

---

# Phase 6 — Storage Layer

## Goal

Persist structured data and relationships.

## Tasks

### PostgreSQL Schema

- [ ] `documents`
- [ ] `sections`
- [ ] `chunks`
- [ ] `images`

### Relationships

- [ ] `chunk -> section`
- [ ] `section -> images`
- [ ] `document -> sections`

### Image Storage

- [ ] Save images locally
- [ ] Store paths in DB

### Validation

- [ ] Query:
  - [ ] `chunk -> section`
  - [ ] `section -> images`
- [ ] Confirm no orphan records

### Exit Criteria

- [ ] Data integrity verified

---

# Phase 7 — Retrieval System

## Goal

Implement hybrid retrieval.

## Tasks

### Lexical Search

- [ ] PostgreSQL FTS setup
- [ ] Query chunk text

### Semantic Search

- [ ] FAISS / Weaviate search
- [ ] Top-k retrieval

### Image Retrieval

- [ ] Search:
  - [ ] description
  - [ ] labels

### Merge Logic

- [ ] Implement RRF
- [ ] Deduplicate results

### Validation

- [ ] Run sample queries
- [ ] Check:
  - [ ] relevant chunks appear
  - [ ] image-related queries work

### Exit Criteria

- [ ] Retrieval returns correct top results

---

# Phase 8 — Context Builder

## Goal

Prepare Claude-ready input.

## Tasks

### Assembly Rules

- [ ] Select top-k chunks
- [ ] Deduplicate same-section
- [ ] Attach image descriptions
- [ ] Include references

### Token Control

- [ ] Enforce max token limit
- [ ] Prioritize:
  - [ ] top chunks
  - [ ] relevant images

### Ordering

- [ ] Sort by page order

### Validation

- [ ] Inspect context output
- [ ] Ensure:
  - [ ] no irrelevant chunks
  - [ ] images included when needed

### Exit Criteria

- [ ] Context is clean and bounded

---

# Phase 9 — Claude Answering

## Goal

Generate grounded responses.

## Tasks

### Prompt Design

- [ ] Strict system prompt
- [ ] Context-only answering rule

### API Integration

- [ ] Send context + query
- [ ] Receive answer

### Output Format

- [ ] `answer`
- [ ] `references`
- [ ] `image_ids`

### Validation

- [ ] Run 20+ queries
- [ ] Check:
  - [ ] correctness
  - [ ] no hallucination
  - [ ] references included

### Exit Criteria

- [ ] Answers are grounded and accurate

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

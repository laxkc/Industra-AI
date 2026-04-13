# Tech Stack

## 1. Purpose

Build a system that:

- Reads PDF documents
- Understands both text and images
- Answers user questions accurately
- Uses Claude for reasoning and answer generation

## 2. Stack Overview

The system is organized into four main layers:

- Frontend: Next.js
- Backend: FastAPI
- Database and search: PostgreSQL and Weaviate
- Reasoning layer: Claude API

High-level structure:

```text
Next.js -> FastAPI -> PostgreSQL + Weaviate -> Claude API
```

## 3. Backend

### Tool

- FastAPI

### What It Does

- Handles API requests
- Processes PDF ingestion workflows
- Calls Claude for parsing and answer generation
- Manages retrieval and context assembly

## 4. LLM Core Intelligence

### Tool

- Claude

### What It Does

- Reads page-level text and image context
- Understands diagrams and figure descriptions
- Performs reasoning over retrieved evidence
- Generates grounded answers with references

## 5. PDF Processing

### Tools

- PyMuPDF
- pdfplumber

### What They Do

- `PyMuPDF`: split PDF pages and extract images
- `pdfplumber`: extract page text

## 6. Search and Retrieval

### Semantic Search Tool

- Weaviate

### What It Does

- Stores embeddings for semantic retrieval
- Finds relevant chunks for a user query
- Supports the semantic side of hybrid retrieval

## 7. Embeddings

### Tool

- BGE-M3

### What It Does

- Converts text chunks into vectors
- Enables semantic similarity search in Weaviate

## 8. Database

### Tool

- PostgreSQL

### What It Stores

- Documents
- Sections
- Chunks
- Image metadata
- Relationships between stored records

## 9. Storage

### Type

- Local storage for now

### What It Stores

- Uploaded PDFs
- Extracted images and diagrams

## 10. Background Jobs

### Tools

- Celery
- Redis

### What They Do

- Run PDF processing asynchronously
- Handle long-running ingestion tasks
- Prevent blocking of API requests

## 11. Frontend

### Tool

- Next.js

### What It Does

- Upload PDFs
- Accept user questions
- Display answers, references, and related images

## 12. System Flow

### Document Ingestion Flow

```text
Upload PDF
-> FastAPI
-> PyMuPDF + pdfplumber
-> Claude for page parsing
-> PostgreSQL + Weaviate
```

### Question Answering Flow

```text
User question
-> FastAPI
-> Weaviate retrieval
-> Claude answer generation
-> Next.js result display
```

## 13. Final Summary

- FastAPI is the backend orchestration layer.
- Claude is the reasoning and answer-generation engine.
- Weaviate provides semantic retrieval.
- PostgreSQL stores structured document data and metadata.
- BGE-M3 provides embeddings for retrieval.
- PyMuPDF and pdfplumber handle PDF extraction.
- Celery and Redis handle background processing.
- Next.js provides the user interface.
"""
Weaviate vector store for chunk embeddings.

Collection name comes from app.config.WEAVIATE_COLLECTION (default: "Chunks").

Schema
------
Collection : Chunks
Vectorizer : none  (vectors supplied manually from BGE-M3)
Vector index: HNSW, cosine distance
Properties:
  chunk_id        text   — PostgreSQL chunk UUID
  document_id     text   — document UUID (used for delete-by-document)
  chunk_type      text   — text | steps | figure | table
  section_heading text
  page_number     int
  text            text   — full chunk text (returned in search results)
  image_path      text   — nullable; set for figure chunks

Public API
----------
ensure_collection()                        → create collection if missing
delete_document_chunks(document_id)        → wipe all vectors for a document
upsert_chunks(objects, batch_size=100)     → insert with supplied vectors
search(query_vector, top_k, filters)       → list[SearchHit]
"""

from __future__ import annotations

from dataclasses import dataclass

import weaviate
import weaviate.classes as wvc
from weaviate.classes.config import Configure, Property, DataType, VectorDistances
from weaviate.classes.data import DataObject
from weaviate.classes.query import Filter

from app.config import WEAVIATE_URL, WEAVIATE_COLLECTION


# ── Result dataclass ──────────────────────────────────────────────────────────

@dataclass
class SearchHit:
    chunk_id: str
    document_id: str
    chunk_type: str
    section_heading: str
    page_number: int
    text: str
    image_path: str | None
    score: float


# ── Collection management ─────────────────────────────────────────────────────

def _get_client() -> weaviate.WeaviateClient:
    """Open a new Weaviate connection. Caller is responsible for closing it."""
    return weaviate.connect_to_local(
        host=WEAVIATE_URL.replace("http://", "").split(":")[0],
        port=int(WEAVIATE_URL.split(":")[-1]),
    )


def ensure_collection() -> None:
    """
    Create the Chunks collection if it does not already exist.
    Idempotent — safe to call on every startup.
    """
    client = _get_client()
    try:
        if client.collections.exists(WEAVIATE_COLLECTION):
            return

        client.collections.create(
            name=WEAVIATE_COLLECTION,
            vectorizer_config=Configure.Vectorizer.none(),
            vector_index_config=Configure.VectorIndex.hnsw(
                distance_metric=VectorDistances.COSINE,
            ),
            properties=[
                Property(name="chunk_id",        data_type=DataType.TEXT,   skip_vectorization=True),
                Property(name="document_id",     data_type=DataType.TEXT,   skip_vectorization=True),
                Property(name="chunk_type",      data_type=DataType.TEXT,   skip_vectorization=True),
                Property(name="section_heading", data_type=DataType.TEXT,   skip_vectorization=True),
                Property(name="page_number",     data_type=DataType.INT,    skip_vectorization=True),
                Property(name="text",            data_type=DataType.TEXT,   skip_vectorization=True),
                Property(name="image_path",      data_type=DataType.TEXT,   skip_vectorization=True),
            ],
        )
    finally:
        client.close()


def delete_document_chunks(document_id: str) -> None:
    """Remove all Weaviate objects that belong to this document."""
    client = _get_client()
    try:
        collection = client.collections.get(WEAVIATE_COLLECTION)
        collection.data.delete_many(
            where=Filter.by_property("document_id").equal(document_id)
        )
    finally:
        client.close()


# ── Batch upsert ──────────────────────────────────────────────────────────────

@dataclass
class ChunkObject:
    chunk_id: str
    document_id: str
    chunk_type: str
    section_heading: str
    page_number: int
    text: str
    image_path: str | None
    vector: list[float]


def upsert_chunks(objects: list[ChunkObject], batch_size: int = 100) -> int:
    """
    Insert chunk objects with their BGE-M3 vectors into Weaviate.
    Returns the number of objects inserted.
    """
    if not objects:
        return 0

    client = _get_client()
    try:
        collection = client.collections.get(WEAVIATE_COLLECTION)
        inserted = 0

        for start in range(0, len(objects), batch_size):
            batch = objects[start : start + batch_size]
            data_objects = [
                DataObject(
                    properties={
                        "chunk_id":        obj.chunk_id,
                        "document_id":     obj.document_id,
                        "chunk_type":      obj.chunk_type,
                        "section_heading": obj.section_heading,
                        "page_number":     obj.page_number,
                        "text":            obj.text,
                        "image_path":      obj.image_path or "",
                    },
                    vector=obj.vector,
                )
                for obj in batch
            ]
            response = collection.data.insert_many(data_objects)
            inserted += len(batch) - len(response.errors)
            if response.errors:
                # Log errors but don't abort — partial insert is better than none
                for idx, err in response.errors.items():
                    print(f"[weaviate] insert error at batch offset {idx}: {err.message}")

        return inserted
    finally:
        client.close()


# ── Vector search ─────────────────────────────────────────────────────────────

def search(
    query_vector: list[float],
    top_k: int = 10,
    document_id: str | None = None,
    chunk_type: str | None = None,
) -> list[SearchHit]:
    """
    Run a cosine-similarity nearest-neighbour search.

    Optional filters:
      document_id — restrict to a single document
      chunk_type  — restrict to a specific chunk type
    """
    client = _get_client()
    try:
        collection = client.collections.get(WEAVIATE_COLLECTION)

        # Build filter chain
        filters = None
        if document_id:
            filters = Filter.by_property("document_id").equal(document_id)
        if chunk_type:
            type_filter = Filter.by_property("chunk_type").equal(chunk_type)
            filters = type_filter if filters is None else filters & type_filter

        response = collection.query.near_vector(
            near_vector=query_vector,
            limit=top_k,
            filters=filters,
            return_metadata=wvc.query.MetadataQuery(distance=True),
        )

        hits: list[SearchHit] = []
        for obj in response.objects:
            p = obj.properties
            # Weaviate cosine distance: 0 = identical, 2 = opposite
            # Convert to similarity score: 1 - distance (range 0→1)
            dist = obj.metadata.distance if obj.metadata and obj.metadata.distance is not None else 1.0
            score = round(1.0 - dist, 4)
            hits.append(SearchHit(
                chunk_id=p.get("chunk_id", ""),
                document_id=p.get("document_id", ""),
                chunk_type=p.get("chunk_type", ""),
                section_heading=p.get("section_heading", ""),
                page_number=int(p.get("page_number", 0)),
                text=p.get("text", ""),
                image_path=p.get("image_path") or None,
                score=score,
            ))

        return hits
    finally:
        client.close()

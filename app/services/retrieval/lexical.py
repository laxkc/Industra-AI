"""
Lexical retrieval — PostgreSQL Full-Text Search.

Uses the generated tsvector column `chunks.text_tsv` (GIN-indexed) added in
Phase 7 schema migration.  Queries are converted with `websearch_to_tsquery`
so plain natural-language strings work without manual & / | operators.

Ranking uses `ts_rank_cd` (cover density) which rewards multiple close
occurrences of query terms — better signal for our short chunk texts than
plain `ts_rank`.

Public API
----------
  search_lexical(query, version_id, top_k) → list[LexicalHit]
"""

from __future__ import annotations

from dataclasses import dataclass

from app.database import get_db


@dataclass
class LexicalHit:
    chunk_id: str
    chunk_type: str
    page_number: int
    section_heading: str
    text: str
    image_path: str | None
    bm25_rank: float   # ts_rank_cd score (higher = better match)


def _or_tsquery(query: str) -> str:
    """
    Build a lenient OR tsquery string from raw query words.

    Strips short tokens (≤2 chars) and English stop words, then joins
    the rest with | so ANY term match counts.  Used as fallback when the
    strict AND websearch_to_tsquery returns no results.
    """
    _STOPWORDS = {"the", "a", "an", "in", "on", "at", "to", "for", "of",
                  "and", "or", "is", "are", "was", "be", "it", "its", "how",
                  "what", "does", "do", "with"}
    tokens = [
        w.strip(".,;:!?\"'()-")
        for w in query.lower().split()
        if len(w.strip(".,;:!?\"'()-")) > 2
        and w.lower() not in _STOPWORDS
    ]
    if not tokens:
        return ""
    # to_tsquery wants words joined by | and each word lexed individually
    return " | ".join(tokens)


def _run_fts(conn, tsq_sql: str, tsq_param: str, version_id: str, top_k: int):
    """Execute a FTS query and return rows."""
    return conn.execute(
        f"""
        SELECT
            id,
            chunk_type,
            page_number,
            section_heading,
            text,
            image_path,
            ts_rank_cd(text_tsv, tsq) AS rank
        FROM chunks,
             {tsq_sql} AS tsq
        WHERE document_version_id = %s
          AND text_tsv @@ tsq
        ORDER BY rank DESC
        LIMIT %s
        """,
        (tsq_param, version_id, top_k),
    ).fetchall()


def search_lexical(
    query: str,
    version_id: str,
    top_k: int = 20,
) -> list[LexicalHit]:
    """
    Run a full-text search over the chunks table for a given document version.

    Strategy:
      1. Try strict AND semantics via websearch_to_tsquery (handles phrases,
         negation, quoted strings).
      2. If that returns no results — common for technical terms with
         atypical tokenisation (e.g. "20A", "ER70S-6") — fall back to a
         lenient OR query built from individual tokens.

    Returns up to top_k hits ranked by cover-density ts_rank_cd.
    """
    if not query.strip():
        return []

    with get_db() as conn:
        # ── Pass 1: strict AND via websearch_to_tsquery ───────────────────
        rows = _run_fts(
            conn,
            "websearch_to_tsquery('english', %s)",
            query,
            version_id,
            top_k,
        )

        # ── Pass 2: lenient OR fallback ───────────────────────────────────
        if not rows:
            or_q = _or_tsquery(query)
            if or_q:
                rows = _run_fts(
                    conn,
                    "to_tsquery('english', %s)",
                    or_q,
                    version_id,
                    top_k,
                )

    return [
        LexicalHit(
            chunk_id=str(r["id"]),
            chunk_type=r["chunk_type"],
            page_number=r["page_number"],
            section_heading=r["section_heading"],
            text=r["text"],
            image_path=r["image_path"],
            bm25_rank=float(r["rank"]),
        )
        for r in rows
    ]

"""Pre-LLM guards: document-readiness check + the templated zero-evidence
response, plus the ``TurnResult`` dataclass that callers persist."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from app.database import get_db
from app.retrieval import RetrievalResult
from app.schemas.response import Response

from .events import Event


logger = logging.getLogger(__name__)


def _document_is_ready(document_id: str) -> bool:
    """True when the ``documents`` row exists and has reached the
    ``embedded`` status (ingestion finished).  Any earlier status
    (uploaded / parsing / chunking / …) fails this check — the
    chunks table is empty or partial and retrieval would return
    misleading results.

    Defensive: a DB error is treated as "not ready" rather than
    raising, so a Postgres blip doesn't 500 the user's turn.
    """
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT status FROM documents WHERE id = %s",
                (document_id,),
            ).fetchone()
    except Exception:
        logger.exception("document readiness lookup failed for %s", document_id)
        return False
    if not row:
        return False
    status = row["status"] if isinstance(row, dict) else row[0]
    return str(status) == "embedded"


def _no_evidence_response(question: str, document_id: str) -> Response:
    """Templated "nothing found" Response used when retrieval returns
    zero hits.  Stays out of Claude's hands so we can't hallucinate a
    value that isn't in the manual.  ``confidence_band="low"`` lets
    the frontend render the existing low-confidence styling."""
    _ = question, document_id   # reserved for a future "try rephrasing …" line
    return Response(
        answer_text=(
            "I couldn't find information about this in the uploaded "
            "document. Try rephrasing, or check whether the topic is "
            "covered in the manual."
        ),
        citations=[],
        artifact_payload=None,
        safety_notes=[],
        confidence_band="low",
        skill_used="generate_answer.md",
        intent="question",
    )


@dataclass
class TurnResult:
    question: str
    session_id: str | None
    document_id: str | None
    intent: str
    skill_used: str
    evidence: list[RetrievalResult] = field(default_factory=list)
    was_truncated: bool = False
    response: Response | None = None
    events: list[Event] = field(default_factory=list)
    error: str | None = None
    # Which fallback layer produced the response.  ``"primary"`` for
    # normal success, ``"no_memory"`` when the no-memory fallback fired,
    # ``"template"`` when the deterministic template served the user.
    # Persisted as ``agent_source`` for ops dashboards.
    layer_used: str = "primary"
    # Phase E — per-turn cost telemetry.  Aggregated across every Claude
    # call the turn made (intent + main + retries + memory-loop iterations
    # + suggestions).  ``cost_metrics`` matches the JSONB column on
    # ``session_queries`` and is what ops dashboards read.
    cost_metrics: dict = field(default_factory=dict)
    # Phase H — coverage signal from ``assess_coverage``.  Phase J reads
    # ``coverage.confidence_cap`` to honestly downgrade Claude's claimed
    # confidence on weak retrieval.  Typed as ``object`` to avoid a
    # circular import with the coverage module.
    coverage: object | None = None
    # Phase I — grounding verifier result.  Same untyped pattern.  None
    # when GROUNDING_VERIFIER_ENABLED=False or on the template path.
    grounding: object | None = None
    # Phase J — confidence calibration breakdown for telemetry.  Persisted
    # to ``session_queries.confidence_metrics`` JSONB; lets ops dashboards
    # explain why a turn was downgraded ("coverage" vs "grounding" vs
    # "model").
    confidence_metrics: dict = field(default_factory=dict)

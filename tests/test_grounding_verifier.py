"""Phase I — grounding verifier tests."""
from __future__ import annotations

import pytest

from app.responder import GroundingResult, verify_grounding
from app.retrieval import RetrievalResult
from app.schemas.response import Citation


def _chunk(chunk_id: str, text: str, page: int = 1) -> RetrievalResult:
    return RetrievalResult(
        chunk_id=chunk_id, chunk_type="text", page_number=page,
        section_heading="S", text=text, image_path=None,
        rrf_score=0.03, semantic_rank=1, lexical_rank=1,
    )


def _cite(page: int = 1) -> Citation:
    return Citation(page=page, section="S", document_id="d")


def test_empty_answer_neutral():
    """Empty answer text → grounded=True, neutral cap (don't penalize
    paths that haven't produced an answer yet)."""
    r = verify_grounding("", [], [])
    assert isinstance(r, GroundingResult)
    assert r.grounded is True
    assert r.confidence_cap == "high"
    assert r.reason == "empty_answer"


def test_grounded_answer_passes_all_checks():
    """All numbers anchored, every claim cited, citation N within range."""
    chunks = [_chunk("c1", "Plug Ground Clamp into Positive Socket. Duty cycle 25% at 200 A.")]
    text = "Connect to positive socket [1]. Duty cycle is 25% at 200 A [1]."
    r = verify_grounding(text, [_cite(1)], chunks)
    assert r.grounded is True
    assert r.confidence_cap == "high"
    assert r.uncited_claim_count == 0
    assert r.invalid_citation_count == 0
    assert r.unanchored_number_count == 0


def test_invalid_citation_caps_low():
    """Citation [99] but only 1 chunk → flagged as invalid → cap low."""
    chunks = [_chunk("c1", "any content")]
    r = verify_grounding("See evidence [99].", [_cite()], chunks)
    assert r.invalid_citation_count == 1
    assert r.confidence_cap == "low"
    assert r.grounded is False


def test_unanchored_number_one_minor_issue():
    """One unanchored number → cap medium (one_minor_issue)."""
    chunks = [_chunk("c1", "Plug Ground Clamp into Positive Socket.")]
    r = verify_grounding("Use 999 V [1] for welding.", [_cite()], chunks)
    assert r.unanchored_number_count == 1
    assert r.confidence_cap == "medium"
    assert r.grounded is False


def test_uncited_claim_one_minor_issue():
    """One uncited claim sentence → medium."""
    chunks = [_chunk("c1", "Duty cycle 25% at 200 A.")]
    # The claim sentence has a numeric+unit but no [N] marker on it OR
    # the previous sentence.
    r = verify_grounding("Use 200 A for the duty cycle.", [_cite()], chunks)
    assert r.uncited_claim_count == 1
    assert r.confidence_cap == "medium"


def test_multiple_issues_cap_low():
    """Two unanchored numbers → cap low (multiple_issues)."""
    chunks = [_chunk("c1", "Some content.")]
    r = verify_grounding(
        "Use 999 V at 1234 ipm and 5%.", [_cite()], chunks,
    )
    # 3 numeric+unit tokens, none anchored.
    assert r.unanchored_number_count == 3
    assert r.confidence_cap == "low"


def test_citation_carries_to_next_sentence():
    """A citation on the previous sentence covers the current one too."""
    chunks = [_chunk("c1", "Set duty cycle to 25%. Maximum continuous output is 200 A.")]
    text = "Set duty cycle to 25% [1].  Maximum continuous output is 200 A."
    r = verify_grounding(text, [_cite()], chunks)
    # Both sentences have numeric claims but the [1] on sentence 1
    # covers sentence 2.
    assert r.uncited_claim_count == 0


def test_event_payload_shape():
    chunks = [_chunk("c1", "any content.")]
    r = verify_grounding("trivial answer.", [], chunks)
    payload = r.as_event_payload()
    expected_keys = {
        "grounded", "uncited_claims", "invalid_citations",
        "unanchored_numbers", "reason", "confidence_cap",
    }
    assert set(payload.keys()) == expected_keys

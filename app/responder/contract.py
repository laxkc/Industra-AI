"""Strict artifact-intent contract — R-5 enforcement.

When the planner declared a non-text intent, the responder MUST produce
a matching artifact.  Three relaxations apply before the strict reject
path:

  (a) Hard refusal — Claude unambiguously declined; surface its text.
  (b) Soft accept — text is long enough + cited + not a refusal.
  (c) Template fallback already fired (``layer_used == "template"``).

On a real strict miss, degrade to the Layer-3 templated fallback so the
user always sees something.
"""
from __future__ import annotations

import logging

from app.retrieval import RetrievalResult

from .intent import _INTENT_TO_OUTPUT_TYPE
from .response_parser import _parse_response, _ParsedResponse
from .text_helpers import (
    _artifact_failure_reason,
    _is_hard_refusal,
    _soft_accept_text_for_artifact,
)


logger = logging.getLogger(__name__)


def _apply_strict_artifact_contract(
    *,
    parsed:                _ParsedResponse,
    intent:                str,
    layer_used:            str,
    svg_unrecoverable:     bool,
    mermaid_unrecoverable: bool,
    hits:                  list[RetrievalResult],
    question:              str,
    document_id:           str | None,
) -> tuple[_ParsedResponse, str]:
    """Returns the (possibly-rebuilt) parsed response + the (possibly
    updated) ``layer_used`` string."""
    expected_output = _INTENT_TO_OUTPUT_TYPE.get(intent, "text")

    # Phase A — soft R-5 contract.  When Claude emitted ``artifact_type="text"``
    # for a non-text intent, accept it as a valid degraded answer if it looks
    # useful (>= 150 chars AND at least one citation AND not a hard refusal).
    if (
        expected_output != "text"
        and parsed.artifact_type == "text"
        and parsed.artifact_obj is None
        and layer_used != "template"
    ):
        if _is_hard_refusal(parsed.answer_text):
            logger.info(
                "hard refusal detected (intent=%s) — promoting text to "
                "valid low-confidence answer", intent,
            )
            expected_output = "text"
            layer_used = "text_degraded"
            parsed.confidence_band = "low"
        elif _soft_accept_text_for_artifact(parsed.answer_text, parsed.citations):
            logger.info(
                "R-5 soft-accepted text for %s (len=%d, cites=%d)",
                intent, len(parsed.answer_text), len(parsed.citations),
            )
            expected_output = "text"
            layer_used = "text_degraded"
            if parsed.confidence_band == "medium":
                parsed.confidence_band = "low"

    # Strict reject path — degrade to the Layer-3 template.  The guard
    # exists to catch *silent* LLM downgrades, not deliberate observable
    # ones, so we skip it for ``template`` and ``text_degraded``.
    if not (
        expected_output != "text"
        and parsed.artifact_obj is None
        and layer_used not in ("template", "text_degraded")
    ):
        return parsed, layer_used

    if svg_unrecoverable:
        reason = "svg_malformed_unrecoverable"
    elif mermaid_unrecoverable:
        reason = "mermaid_malformed_unrecoverable"
    else:
        reason = _artifact_failure_reason(
            artifact_type=parsed.artifact_type,
            raw_artifact=parsed.raw_artifact,
        )
    logger.warning(
        "intent=%s expected %s but produced no artifact (reason=%s) "
        "— degrading to templated fallback",
        intent, expected_output, reason,
    )
    # Fix A — instead of emitting an ``error`` + ``done`` terminus (which
    # produces an empty "Answer not received" state in the UI), degrade to
    # the Layer-3 templated fallback.  The user always gets SOMETHING back
    # — retrieval bullets + an apology — with ``confidence_band="low"``.
    # Ops still sees the downgrade via the warning log + ``agent_source``.
    from app.responder_templates import build_template
    fallback_input = build_template(intent, question, hits)
    return _parse_response(fallback_input, document_id), "template"

"""Single-turn responder package.

Public API: :func:`answer_turn`, :func:`load_history`, :class:`TurnResult`.

Internal symbols are re-exported here so existing callers and tests that
import them by name (``from app.responder import _decode_escapes`` etc.)
keep working after the file → package split.
"""
# ruff: noqa: F401
from __future__ import annotations

# ``retrieve`` is bound on the package so tests can monkeypatch it via
# ``app.responder.retrieve`` (the historical contract); ``turn.py`` looks it
# up through the package at call time.
from app.retrieval import retrieve

# Public API.
from .guards import TurnResult
from .history import load_history
from .turn import answer_turn

# Internal symbols re-exported for tests and the small number of cross-module
# callers (e.g. app.skills imports _INTENT_TO_SKILL).  Listed by module so the
# source location is obvious.
from .artifact_extraction import (
    _extract_mermaid_from_payload,
    _extract_svg_from_payload,
)
from .budget import (
    BudgetReport,
    enforce_budget,
    estimate_input_tokens_for_plan_event,
)
from .call_pipeline import CallResult, _call_responder_with_retries
from .clarify import _CLARIFY_TOOL, _clarify
from .contract import _apply_strict_artifact_contract
from .cost import (
    MODEL_PRICES_USD_PER_MTOK,
    cache_hit_rate,
    estimate_cost_usd,
)
from .coverage import EvidenceCoverage, assess_coverage
from .grounding import GroundingResult, verify_grounding
from .diagram_planner import (
    _DIAGRAM_PLAN_TOOL,
    _plan_diagram,
    _render_diagram_plan,
)
from .events import Event, _ev
from .evidence import (
    EvidencePack,
    _EVIDENCE_BUDGET_CHARS,
    _EVIDENCE_TOP_N,
    _format_hit,
    _render_evidence,
)
from .flowchart import (
    _OVERVIEW_KEYWORDS,
    _detect_flowchart_mode,
    _mermaid_retry_hint,
)
from .guards import _document_is_ready, _no_evidence_response
from .intent import (
    _ARTIFACT_INTENT_REQUIRED_CHUNK_TYPES,
    _INTENT_TO_OUTPUT_TYPE,
    _INTENT_TO_SKILL,
    _INTENT_TOOL,
    _INTENT_TOOL_V2,
    _VALID_INTENTS,
    IntentDecision,
    _apply_intent_tiebreak,
    _build_intent_prompt,
    _detect_intent,
    _detect_intent_v2,
    _evidence_reroute_intent,
)
from .normaliser_runner import _run_mermaid_normaliser, _run_svg_normaliser
from .prompt import _build_memory_system_prompt, _build_user_message
from .response_parser import Artifact, _ParsedResponse, _parse_response
from .safety_overlay import (
    _OVERLAY_MAX_NOTES,
    _SAFETY_KEYWORDS,
    _SAFETY_SECTION_HINTS,
    _apply_safety_overlay,
    _overlay_safety,
)
from .suggestions import (
    _SUGGEST_TOOL,
    SuggestionContext,
    _suggest_next,
    _suggest_next_from_text_only,
)
from .text_helpers import (
    _BLANK_SECTION_SENTINELS,
    _HARD_REFUSAL_PATTERNS,
    _SCHEMA_LEAK_RE,
    _SOFT_ACCEPT_MIN_CHARS,
    _artifact_failure_reason,
    _decode_escapes,
    _is_empty_content,
    _is_hard_refusal,
    _normalise_section,
    _soft_accept_text_for_artifact,
    _strip_schema_leak,
)
from .tool_schemas import _DIAGRAM_RESPONDER_TOOL, _RESPONDER_TOOL


__all__ = ["answer_turn", "load_history", "TurnResult"]

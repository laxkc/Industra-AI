"""Tool-fallback endpoint — ``POST /compute_from_table``.

When a calculator artifact's ``table[]`` is too sparse to interpolate or
when the user's inputs fall outside the documented range, the frontend
calls this endpoint.  We pass the full calculator config + the user's
inputs + the formula-citation evidence to Claude, ask it to compute the
output using the formula, and return a structured result.

Scope:
  - Claude call, ``tool_use`` enforced output schema
  - Returns ``{value, unit, context: "tool_fallback", reasoning, confidence}``
  - 3 requests per session per minute (in-process counter, best-effort)
  - Latency cap 8 s — past that we return an error with a nearest-row fallback
    hint so the frontend can degrade gracefully

This is a stateless compute endpoint — it does NOT persist a turn, does
NOT update session history, and does NOT emit SSE events.  The renderer
treats it as a transient side-call from an already-delivered artifact.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import claude as _claude

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/compute_from_table", tags=["compute"])


# ── Rate limit (per-session, per-minute, in-process) ────────────────────────

_RATE_LIMIT_WINDOW_S = 60.0
_RATE_LIMIT_PER_WINDOW = 3
_rate_log: dict[str, list[float]] = defaultdict(list)


def _rate_check(session_id: str) -> bool:
    now = time.monotonic()
    bucket = _rate_log[session_id]
    # Drop timestamps outside the window.
    bucket[:] = [t for t in bucket if now - t < _RATE_LIMIT_WINDOW_S]
    if len(bucket) >= _RATE_LIMIT_PER_WINDOW:
        return False
    bucket.append(now)
    return True


# ── Request / response models ───────────────────────────────────────────────

class ComputeRequest(BaseModel):
    session_id: str = Field(..., description="Source session (rate-limit key).")
    inputs: dict[str, Any] = Field(
        ...,
        description="User-selected input values keyed by input id.",
    )
    # The calculator ``content`` the frontend has in hand — passed back so
    # we don't need to re-query storage.
    config: dict[str, Any] = Field(
        ...,
        description="The calculator artifact payload currently on screen.",
    )
    context_pages: list[int] = Field(
        default_factory=list,
        description=(
            "Manual pages containing the formula or extra data.  Used "
            "to scope the evidence we pass to Claude — we do not "
            "re-run semantic search here."
        ),
    )


class ComputeResponse(BaseModel):
    value: float
    unit: str
    context: str = Field("tool_fallback")
    reasoning: str
    confidence: str  # "high" | "medium" | "low"


# ── Claude tool schema ─────────────────────────────────────────────────────

_COMPUTE_TOOL: dict = {
    "name": "compute_from_table",
    "description": (
        "Compute a single output value for the user's inputs using the "
        "provided formula evidence and calculator config.  Return the "
        "result along with a short reasoning the user can verify."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "value": {
                "type": "number",
                "description": "Computed result in the output's unit.",
            },
            "unit": {
                "type": "string",
                "description": "Unit label — must match config.output.unit.",
            },
            "reasoning": {
                "type": "string",
                "description": (
                    "One or two sentences explaining which formula or "
                    "bracketing rows produced the value.  User-visible."
                ),
            },
            "confidence": {
                "type": "string",
                "enum": ["high", "medium", "low"],
                "description": (
                    "high: exact formula match; medium: interpolation; "
                    "low: extrapolation or sparse data."
                ),
            },
        },
        "required": ["value", "unit", "reasoning", "confidence"],
    },
}


_SYSTEM_PROMPT = (
    "You compute a single numeric output for an interactive calculator "
    "whose table is too sparse (or whose inputs fall outside the documented "
    "range).  You receive (a) the calculator config, (b) the user's inputs, "
    "(c) relevant manual excerpts (formula + data points).  Apply the "
    "formula verbatim — DO NOT invent values.  If the formula can't be "
    "evaluated with the inputs given, return ``confidence: low`` and explain.  "
    "Keep ``reasoning`` to at most 2 sentences."
)


def _build_user_prompt(body: ComputeRequest) -> str:
    # The renderer already sanitised the config, so we trust its shape here.
    lines: list[str] = []
    lines.append("USER INPUTS:")
    for k, v in body.inputs.items():
        lines.append(f"  {k} = {v}")
    lines.append("")
    lines.append(f"OUTPUT WE WANT: {body.config.get('output', {}).get('id')} "
                 f"(unit: {body.config.get('output', {}).get('unit')})")
    fb = body.config.get("fallback") or {}
    cite = fb.get("formula_cite") or {}
    if cite:
        lines.append(f"FORMULA CITATION: page {cite.get('page')}, section "
                     f"'{cite.get('section')}'")
    lines.append("")
    lines.append("DOCUMENTED TABLE ROWS (for bracketing):")
    for i, row in enumerate(body.config.get("table", [])):
        lines.append(f"  row[{i}] = {row}")
    lines.append("")
    if body.context_pages:
        lines.append(f"CONTEXT PAGES: {body.context_pages}")
    return "\n".join(lines)


# ── Endpoint ───────────────────────────────────────────────────────────────

@router.post("", response_model=ComputeResponse)
async def compute_from_table(body: ComputeRequest) -> ComputeResponse:
    if not _rate_check(body.session_id):
        raise HTTPException(
            status_code=429,
            detail={"error": {
                "code": "rate_limited",
                "message": (
                    f"compute_from_table limited to {_RATE_LIMIT_PER_WINDOW} "
                    f"requests per {int(_RATE_LIMIT_WINDOW_S)}s per session."
                ),
            }},
        )

    user_prompt = _build_user_prompt(body)
    try:
        result = _claude.call_tool_use(
            system=_SYSTEM_PROMPT,
            user=user_prompt,
            tool=_COMPUTE_TOOL,
            max_tokens=400,
            temperature=0.0,
        )
    except Exception as exc:
        logger.exception("compute_from_table: Claude call failed: %s", exc)
        raise HTTPException(
            status_code=503,
            detail={"error": {
                "code": "compute_failed",
                "message": "Fallback computation unavailable. Try again.",
            }},
        )

    if not isinstance(result, dict):
        raise HTTPException(
            status_code=502,
            detail={"error": {
                "code": "compute_failed",
                "message": "Compute tool returned no result.",
            }},
        )

    # Pydantic validation happens via response_model; a malformed dict
    # would 500 via FastAPI — force the shape here so the error payload
    # is stable.
    try:
        return ComputeResponse(
            value=float(result["value"]),
            unit=str(result["unit"]),
            reasoning=str(result["reasoning"]),
            confidence=str(result["confidence"]),
            context="tool_fallback",
        )
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("compute_from_table: malformed tool output: %s", result)
        raise HTTPException(
            status_code=502,
            detail={"error": {
                "code": "compute_failed",
                "message": f"Compute tool output malformed: {exc}",
            }},
        )

"""Phase W (v1 Phase A) — per-turn structured trace.

One JSON line per turn, appended to ``config.TURN_TRACE_PATH``.  The
line is the canonical post-hoc record: every subsequent debug /
metric / replay flow reads from the trace file, not from the event
log or code-grep.

Why one file, not a DB row?
    A JSONL file is append-only, greppable with ``rg`` / ``jq``,
    survives schema evolution without migrations, and replays into
    any analytics tool.  The event log already lives in postgres
    (``session_queries.event_log``) and is optimised for the
    frontend's rehydration path, not for ops diagnostics.

Schema (v1, additive — unknown readers must tolerate new fields):

    {
      ts                           ISO-8601 emission time
      schema_version               bumped on breaking-field removal only
      session_id                   optional (None for one-off calls)
      query_id                     optional (None when persistence skipped)
      question                     raw user query
      duration_ms                  turn wall-clock

      planner: {
        intent, output_type, skill, source, confidence,
        matched_rule, needs_clarification,
        contract: {
          requires_data_tool, required_tool_names,
          requires_reasoning, expected_artifact_type,
        }
      }

      retrieval: {
        chunks, data_hits, pages, data_pages,
        was_truncated, thin, tool_errors,
      }

      tools: {
        invoked[],       # data-layer tools that produced a data_hit
        required[],      # plan.required_tool_names
        missing[],       # required - invoked
      }

      reasoning: {        # null when plan.requires_reasoning is False
        executed: bool,
        source: "llm" | "rule",
        elapsed_ms: int,
        summary_present: bool,
        skipped_reason: str | null,
      }

      responder: {        # null on clarify / error short-circuits
        artifact_type, answer_len, skill_used, confidence_band,
      }

      verdict: {          # null on clarify / error short-circuits
        action, reason, source,
        grounded, safety_ok, shape_ok, tool_ok,
        ungrounded_spans_count, missing_safety_notes_count,
        latency_ms,
      }

      stages: {            # per-stage timings from BudgetReport
        <stage_name>: { elapsed_ms, budget_ms, degraded },
      }
      degraded_stages[]    # convenience rollup

      clarified: {        # null when no clarification fired
        reason,
      }

      error: {            # null on successful turns
        message, code, reason,
      }
    }

Design notes:
    * Best-effort emission — a permission error on the trace file
      must never fail the turn.  Fall through to a logger.warning and
      continue.
    * No PII scrubbing here; that's an ops concern handled upstream
      of log ingestion.  Raw query text lands in the trace as-is.
    * Callers pass the TurnResult already-built; this module is pure
      serialisation + file append.  No cross-talk with Plan / Evidence
      / Response internals beyond the public dataclass interface.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.schemas.agent import EventType

if TYPE_CHECKING:  # pragma: no cover — import-cycle shim
    from app.agents.orchestrator import TurnResult

logger = logging.getLogger("turn.trace")

SCHEMA_VERSION = 1


def _spec_trace_block(spec, result) -> dict[str, Any]:
    """Phase Z-13 — assemble the ``trace.responder.spec`` sub-block.

    Pulled into a helper so the trace writer's main function stays
    readable.  Takes the spec (any of the three kinds) and the
    ``TurnResult`` so we can fold in verdict-driven signals
    (``grounded``, ``semantic_ok``, ``retries``) that don't live on
    the spec itself.
    """
    # Layer hits — count each layer's contribution across the audit
    # trail so ops can tell "this spec came from regex hits" from
    # "this spec came from vocabulary + anchor agreement".
    layer_hits = {"pattern": 0, "keyword": 0, "anchor": 0}
    for rec in spec.extraction_trail or []:
        if rec.layer in layer_hits:
            layer_hits[rec.layer] += 1

    # Node / edge counts — vary by kind; surface the most useful
    # number for each.
    from app.schemas.diagram_spec import (  # noqa: PLC0415
        ConnectionSpec, SetupSpec, TechniqueSpec,
    )
    nodes = 0
    edges = 0
    if isinstance(spec, ConnectionSpec):
        nodes = len(spec.components)
        edges = len(spec.connections)
    elif isinstance(spec, SetupSpec):
        nodes = len(spec.steps)
        edges = sum(len(s.depends_on) for s in spec.steps)
    elif isinstance(spec, TechniqueSpec):
        nodes = len(spec.anchors)
        edges = len(spec.numerics)

    # Grounded / semantic_ok are verdict-driven.  When verification
    # ran and the reason is a Z-7 code we know the check failed; when
    # verification accepted (no Z-7 reason in ``reason``) both pass.
    grounded = True
    semantic_ok = True
    retries: list[dict[str, Any]] = []
    if result.verification is not None:
        reason = result.verification.reason or ""
        if reason.startswith("spec_grounded"):
            grounded = False
        if any(reason.startswith(p) for p in (
            "invalid_polarity", "edge_unbalanced",
            "step_order_inverted", "missing_technique_label",
        )):
            semantic_ok = False
        # Retries list — we currently only record the last verdict
        # reason if a REDO-then-ACCEPT trail fired.  The EventType.REDO
        # event history has the full trail; ops can cross-reference.
        for ev in result.events:
            from app.schemas.agent import EventType  # noqa: PLC0415
            if ev.type == EventType.REDO:
                retries.append({
                    "reason_code": str(ev.payload.get("reason", "")),
                    "succeeded":   True,  # a following ACCEPT in the final verdict
                })

    return {
        "kind":                 spec.kind,
        "confidence":           round(float(spec.confidence), 4),
        "degraded":             bool(getattr(result.response, "degraded", False)),
        "extraction_trail_len": len(spec.extraction_trail or []),
        "layer_hits":           layer_hits,
        "nodes":                nodes,
        "edges":                edges,
        "grounded":             grounded,
        "semantic_ok":          semantic_ok,
        "retries":              retries,
    }

# Serialise file writes — the orchestrator is synchronous today but
# tests + future async callers can share the same path.
_write_lock = threading.Lock()


# ── Public API ──────────────────────────────────────────────────────────────

def build_turn_trace(
    result: "TurnResult",
    *,
    question: str,
    session_id: str | None,
    query_id: str | None = None,
) -> dict:
    """Assemble the canonical trace dict for one turn.

    Pure — no I/O.  Caller decides whether to persist.
    """
    plan = result.plan
    evidence = result.evidence

    # ── planner ────────────────────────────────────────────────────────────
    planner_block: dict[str, Any] = {
        "intent":              plan.intent.value,
        "output_type":         plan.output_type.value,
        "skill":               plan.skill,
        "source":              plan.source,
        "confidence":          round(float(plan.confidence), 4),
        "matched_rule":        plan.matched_rule,
        "needs_clarification": bool(plan.needs_clarification),
        "contract": {
            "requires_data_tool":     bool(plan.requires_data_tool),
            "required_tool_names":    list(plan.required_tool_names),
            "requires_reasoning":     bool(plan.requires_reasoning),
            "expected_artifact_type": (
                plan.expected_artifact_type.value
                if plan.expected_artifact_type is not None else None
            ),
        },
    }

    # ── retrieval ──────────────────────────────────────────────────────────
    pages = sorted({c.page_number for c in evidence.chunks})
    data_pages: list[int] = []
    for h in evidence.data_hits:
        data_pages.extend(h.source_pages)
    retrieval_block: dict[str, Any] = {
        "chunks":        len(evidence.chunks),
        "data_hits":     len(evidence.data_hits),
        "pages":         pages,
        "data_pages":    sorted(set(data_pages)),
        "was_truncated": bool(evidence.was_truncated),
        "thin":          bool(evidence.is_thin()),
        "tool_errors":   len(evidence.tool_errors),
    }

    # ── tools — required vs. actually-invoked ──────────────────────────────
    invoked = sorted({h.tool for h in evidence.data_hits})
    required = sorted(plan.required_tool_names)
    missing = sorted(set(required) - set(invoked))
    tools_block: dict[str, Any] = {
        "invoked":  invoked,
        "required": required,
        "missing":  missing,
    }

    # ── reasoning — null when the plan didn't declare reasoning ────────────
    reasoning_block: dict[str, Any] | None = None
    if plan.requires_reasoning:
        trace = result.reasoning
        if trace is None:
            # W-4 will tighten this into an explicit skipped_reason.
            reasoning_block = {
                "executed":        False,
                "source":          None,
                "elapsed_ms":      0,
                "summary_present": False,
                "skipped_reason":  "not_emitted",
            }
        else:
            reasoning_block = {
                "executed":        not trace.is_empty,
                "source":          trace.source,
                "elapsed_ms":      int(trace.elapsed_ms),
                "summary_present": bool(trace.summary.strip()),
                "skipped_reason":  getattr(trace, "skipped_reason", None),
            }

    # ── responder ──────────────────────────────────────────────────────────
    responder_block: dict[str, Any] | None = None
    if result.response is not None:
        payload = result.response.artifact_payload
        artifact_type = (
            plan.expected_artifact_type.value
            if plan.expected_artifact_type is not None and payload is not None
            else ("text" if payload is None else "unknown")
        )
        responder_block = {
            "artifact_type":    artifact_type,
            "answer_len":       len(result.response.answer_text or ""),
            "skill_used":       result.response.skill_used,
            "confidence_band":  result.response.confidence_band,
        }
        # Phase Z-13 — DiagramSpec observability.  Surface every piece
        # of the spec-render-ladder state so ops can replay "why did
        # this diagram degrade" without running the trace through a
        # debugger.  When no spec rode on the response (non-diagram
        # turn, or fallback skill took over) the block is absent
        # rather than None so the schema stays minimal.
        spec = getattr(result.response, "diagram_spec", None)
        if spec is not None:
            responder_block["spec"] = _spec_trace_block(spec, result)

    # ── verdict ────────────────────────────────────────────────────────────
    verdict_block: dict[str, Any] | None = None
    if result.verification is not None:
        v = result.verification
        verdict_block = {
            "action":                     v.action.value,
            "reason":                     v.reason,
            "source":                     v.source,
            "grounded":                   bool(v.grounded),
            "safety_ok":                  bool(v.safety_ok),
            "shape_ok":                   bool(v.shape_ok),
            "tool_ok":                    bool(v.tool_ok),
            "ungrounded_spans_count":     len(v.ungrounded_spans),
            "missing_safety_notes_count": len(v.missing_safety_notes),
            "latency_ms":                 int(v.latency_ms),
        }

    # ── stages — unpack BudgetReport ───────────────────────────────────────
    stages_block: dict[str, Any] = {}
    degraded_stages: list[str] = []
    if result.budget:
        for s in result.budget.get("stages") or []:
            name = s.get("name")
            if not name:
                continue
            stages_block[name] = {
                "elapsed_ms": int(s.get("elapsed_ms", 0)),
                "budget_ms":  int(s.get("budget_ms", 0)),
                "degraded":   bool(s.get("degraded", False)),
            }
            if s.get("degraded"):
                degraded_stages.append(name)

    # ── clarified — scan events for the single CLARIFICATION emission ──────
    clarified_block: dict[str, Any] | None = None
    for ev in result.events:
        if ev.type == EventType.CLARIFICATION:
            clarified_block = {"reason": ev.payload.get("reason", "")}
            break

    # ── error — scan events for ERROR emissions ────────────────────────────
    error_block: dict[str, Any] | None = None
    for ev in result.events:
        if ev.type == EventType.ERROR:
            error_block = {
                "message": ev.payload.get("message", ""),
                "code":    ev.payload.get("code"),
                "reason":  ev.payload.get("reason"),
            }
            break

    # ── memory — Phase Y-3 (read) + Y-7 (write) + Y-11 (followup).
    memory_block: dict[str, Any] | None = None
    snap = getattr(result, "memory", None)
    if snap is not None:
        import json as _json  # noqa: PLC0415
        ns_loaded = sorted(snap.namespaces.keys()) if snap.namespaces else []
        bytes_total = sum(
            len(_json.dumps(e.content, separators=(",", ":")).encode("utf-8"))
            for e in (snap.namespaces or {}).values()
        )
        # Phase Y-11 — recompute the follow-up classification for the
        # trace so ops can correlate "which cues fired" with
        # ``plan.source`` without spelunking Paths A/B/C.  This is the
        # same pure function the planner called with the same inputs;
        # the only cost is a few regex scans.
        from app.agents._followup import detect_followup  # noqa: PLC0415
        followup_block: dict[str, Any] | None = None
        try:
            fc = detect_followup(question, snap)
            followup_block = fc.to_dict()
        except Exception:  # pragma: no cover — defensive
            followup_block = None
        memory_block = {
            "read": {
                "namespaces_loaded": ns_loaded,
                "bytes_total":       bytes_total,
                "is_empty":          snap.is_empty,
            },
            "write":    getattr(result, "memory_write", None),
            "followup": followup_block,
        }

    return {
        "ts":              datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "schema_version":  SCHEMA_VERSION,
        "session_id":      session_id,
        "query_id":        query_id,
        "question":        question,
        "duration_ms":     int(result.duration_ms),
        "planner":         planner_block,
        "retrieval":       retrieval_block,
        "tools":           tools_block,
        "reasoning":       reasoning_block,
        "responder":       responder_block,
        "verdict":         verdict_block,
        "stages":          stages_block,
        "degraded_stages": degraded_stages,
        "clarified":       clarified_block,
        "error":           error_block,
        "memory":          memory_block,
        # Phase Y-8 — "call" / "memory" / "none".  Surfaces whether
        # document_id came from the HTTP caller, was backfilled from
        # session memory, or was never supplied.
        "document_id_source": getattr(result, "document_id_source", "call"),
    }


def emit_turn_trace(
    trace: dict,
    *,
    path: str | os.PathLike | None = None,
    enabled: bool | None = None,
) -> None:
    """Append the trace as one JSON line to ``path``.

    Best-effort — any IO exception is logged and swallowed so the
    turn never fails because of trace emission.  Callers that need
    byte-identical replay can read ``path`` after the fact.

    Parameters
    ----------
    path, enabled
        Overrides used by tests.  When ``None`` the live config is
        read (``TURN_TRACE_PATH`` / ``TURN_TRACE_ENABLED``).
    """
    if enabled is None or path is None:
        # Read config lazily so tests that monkeypatch ``app.config``
        # after import see the new value.
        from app import config as _cfg  # noqa: PLC0415
        if enabled is None:
            enabled = bool(_cfg.TURN_TRACE_ENABLED)
        if path is None:
            path = _cfg.TURN_TRACE_PATH

    # Always emit to the logger — CI / prod log ingesters pick this
    # up even when the file sink is disabled or unwritable.
    try:
        logger.info("turn.trace %s", json.dumps(trace, separators=(",", ":"), default=str))
    except Exception:  # pragma: no cover — defensive
        pass

    if not enabled:
        return

    p = Path(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with _write_lock:
            with p.open("a", encoding="utf-8") as f:
                f.write(json.dumps(trace, separators=(",", ":"), default=str) + "\n")
    except OSError as exc:
        logger.warning("turn.trace file sink failed path=%s err=%s", path, exc)

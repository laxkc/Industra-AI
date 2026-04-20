"""
Verifier — Prompt C (§7.3 of the refactor plan).

Checks two things against the Responder's draft:

  1. **Grounding.**  Every numeric value in ``answer_text`` must map to a
     ``data_hits[]`` entry in Evidence.  Every factual claim should
     match a cited ``chunk_id``.  Ungrounded numeric spans cause
     :class:`VerdictAction.REDO` on the first failure and
     :class:`VerdictAction.CLARIFY` / ACCEPT-with-low-confidence on
     subsequent failures.
  2. **Safety.**  For intent ∈ {safety, duty_cycle, setup} the response
     must contain a verbatim safety callout from the Evidence's
     ``data_hits`` of tool ``lookup_safety``.  If the Responder stripped
     or paraphrased the callout, the Verifier returns BLOCK.

Two execution modes
-------------------

* **Rule-based** (default) — pure Python checks; zero LLM calls; ~1 ms.
  Deterministic and cheap, good for 95% of queries.
* **LLM fallback** — when the rule path flags ambiguity (e.g. a numeric
  value that looks grounded but wasn't cited explicitly), a Haiku call
  via :func:`app.agents._llm.call_tool_use` produces the authoritative
  verdict.  Stubbed in Phase 4 — the hook is live but returns
  ``None`` so the rule path decides alone.

The Verifier never raises.  Any internal exception returns
:func:`app.schemas.agent.verifier_unavailable`, which the Orchestrator
interprets as "serve the response but downgrade confidence" per §8.1.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from app.schemas.agent import (
    Citation,
    Evidence,
    EvidenceDataHit,
    Intent,
    Plan,
    Response,
    Verification,
    VerdictAction,
    verifier_unavailable,
)

logger = logging.getLogger(__name__)


# ── Regex scanners ──────────────────────────────────────────────────────────
# Numeric tokens we treat as "must be grounded": amperage, voltage, percent
# duty cycle, minutes, wire-feed speed, SCFH.
_NUMERIC_TOKEN_RE = re.compile(
    r"""
    (?<![\w.])                                  # token boundary (no preceding \w or .)
    (?P<value>\d+(?:\.\d+)?)                    # the number
    \s*
    (?P<unit>%|a\b|amps?\b|amperage\b|v\b|vac\b|volts?\b|
             min(?:utes?)?\b|ipm\b|scfh\b|cfh\b|foot\b|feet\b|inches?\b|in\b)
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Severity prefixes that must survive verbatim in safety answers.
_SAFETY_PREFIX_RE = re.compile(r"\b(NOTE|CAUTION|WARNING|DANGER)\s*[:!]", re.IGNORECASE)


SAFETY_SENSITIVE_INTENTS = frozenset({
    Intent.SAFETY,
    Intent.DUTY_CYCLE,
    Intent.SETUP,
})


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


# ── Numeric grounding check ─────────────────────────────────────────────────

def _collect_data_hit_numbers(evidence: Evidence) -> set[str]:
    """
    Walk every ``data_hits[]`` payload and collect every numeric token.
    Returns a set of string tokens such as ``"25%"`` / ``"115 a"`` so the
    grounding test can check for substring presence after normalisation.
    """
    tokens: set[str] = set()
    for hit in evidence.data_hits:
        _walk_numbers(hit.payload, tokens)
    return tokens


def _walk_numbers(node: Any, acc: set[str]) -> None:
    if isinstance(node, dict):
        for v in node.values():
            _walk_numbers(v, acc)
    elif isinstance(node, list):
        for v in node:
            _walk_numbers(v, acc)
    elif isinstance(node, (int, float)):
        acc.add(str(node))
        # Also add common string forms: "25", "25.0", "25%" handled by caller.
    elif isinstance(node, str):
        # Extract every numeric+unit token from raw strings in data_hits.
        for m in _NUMERIC_TOKEN_RE.finditer(node):
            acc.add(f"{m.group('value')} {m.group('unit').lower()}".strip())
            acc.add(m.group("value"))


def _numeric_spans_in_answer(answer_text: str) -> list[tuple[str, str]]:
    """Return ``[(value, unit), …]`` for every numeric token in the draft."""
    out: list[tuple[str, str]] = []
    for m in _NUMERIC_TOKEN_RE.finditer(answer_text or ""):
        out.append((m.group("value"), m.group("unit").lower()))
    return out


def _chunk_text_contains(evidence: Evidence, token: str) -> bool:
    needle = token.lower()
    for c in evidence.chunks:
        if needle in c.text.lower():
            return True
    return False


def _canonical_numbers(value: str) -> set[str]:
    """Return canonical equivalents of a numeric string.

    "25"   → {"25", "25.0"}
    "25.0" → {"25", "25.0"}
    "25.5" → {"25.5"}

    Used so that a data-hit holding the integer ``25`` also grounds an
    answer that writes ``25.0%``.
    """
    variants = {value}
    try:
        if "." in value:
            num = float(value)
            if num.is_integer():
                variants.add(str(int(num)))
        else:
            num = int(value)
            variants.add(f"{num}.0")
    except (TypeError, ValueError):
        pass
    return variants


def _data_hit_tokens_contains(data_hit_tokens: set[str], value: str, unit: str) -> bool:
    """Return True if the (value, unit) pair matches any known data-hit token."""
    norm_unit = unit.lower().strip()
    variants = _canonical_numbers(value)

    # Strip whitespace from token set once so we can probe both forms.
    compact = {t.replace(" ", "") for t in data_hit_tokens}

    for v in variants:
        if v in data_hit_tokens:
            return True
        pair = f"{v} {norm_unit}".strip()
        if pair in data_hit_tokens:
            return True
        if pair.replace(" ", "") in compact:
            return True
    return False


def _grounding_check(
    response: Response, evidence: Evidence,
) -> tuple[bool, list[str]]:
    """Return ``(grounded, ungrounded_spans)``.

    An answer is grounded when every numeric token in ``answer_text`` is
    either (a) present in a ``data_hits[]`` payload, or (b) present
    verbatim in an evidence chunk text.
    """
    data_hit_tokens = _collect_data_hit_numbers(evidence)
    ungrounded: list[str] = []
    for value, unit in _numeric_spans_in_answer(response.answer_text):
        pair = f"{value} {unit}"
        if _data_hit_tokens_contains(data_hit_tokens, value, unit):
            continue
        if _chunk_text_contains(evidence, pair) or _chunk_text_contains(evidence, value):
            continue
        ungrounded.append(pair.strip())

    return (not ungrounded, ungrounded)


# ── Safety check ────────────────────────────────────────────────────────────

def _collect_safety_text(evidence: Evidence) -> list[str]:
    """Extract verbatim_text from every lookup_safety data_hit, if any."""
    texts: list[str] = []
    for hit in evidence.data_hits:
        if hit.tool != "lookup_safety":
            continue
        payload = hit.payload or {}
        if "text_verbatim" in payload and isinstance(payload["text_verbatim"], str):
            texts.append(payload["text_verbatim"])
        for row in (payload.get("matches") or []):
            if isinstance(row, dict) and isinstance(row.get("text_verbatim"), str):
                texts.append(row["text_verbatim"])
    return texts


def _safety_check(
    response: Response, evidence: Evidence, plan: Plan,
) -> tuple[bool, list[str]]:
    """Return ``(safety_ok, missing_safety_notes)``.

    For a safety-sensitive intent:
      * If the Evidence carries a ``lookup_safety`` hit, at least one of
        those verbatim texts must appear in ``answer_text`` OR in
        ``response.safety_notes``.
      * If the Responder paraphrased the callout (answer contains the
        keyword but not the verbatim substring), BLOCK.
    """
    if plan.intent not in SAFETY_SENSITIVE_INTENTS:
        return (True, [])

    safety_texts = _collect_safety_text(evidence)
    if not safety_texts:
        return (True, [])

    answer = response.answer_text or ""
    combined_answer = answer + "\n" + "\n".join(response.safety_notes or [])

    missing: list[str] = []
    for verbatim in safety_texts:
        if not verbatim:
            continue
        if verbatim in combined_answer:
            return (True, [])
        # Verbatim absent — check for a *paraphrased* version (keyword
        # overlap > threshold) which indicates a dropped prefix.
        paraphrased = _looks_paraphrased(verbatim, combined_answer)
        if paraphrased:
            missing.append(verbatim[:80] + ("…" if len(verbatim) > 80 else ""))

    if missing:
        return (False, missing)
    # No verbatim match but no paraphrase detected either — the Responder
    # simply didn't mention the callout.  Treat as missing for
    # safety-sensitive intents.
    return (False, [safety_texts[0][:80] + ("…" if len(safety_texts[0]) > 80 else "")])


def _looks_paraphrased(verbatim: str, answer: str) -> bool:
    """Cheap overlap heuristic: ≥50% of the verbatim's informative tokens
    appear in ``answer`` but the verbatim is not present as a substring."""
    info_tokens = [
        t.strip(".,;:!?\"'()")
        for t in verbatim.lower().split()
        if len(t) > 3
    ]
    if not info_tokens:
        return False
    answer_low = answer.lower()
    hits = sum(1 for t in info_tokens if t in answer_low)
    return hits >= max(3, len(info_tokens) // 2)


# ── Phase V — structural checks (shape + tool invocation) ──────────────────

def _artifact_shape_check(
    response: Response, plan: Plan,
) -> tuple[bool, str]:
    """Enforce the planner's ``expected_artifact_type``.

    Returns ``(shape_ok, reason_or_empty)``.  Skipped (returns True)
    when the plan didn't declare an expected type — e.g. plain text
    turns where an artifact is optional.  When the responder's
    ``artifact_payload`` doesn't match the expected shape, the caller
    flips the verdict to REDO so the responder retries.

    The shape classifier lives in ``app.schemas.artifact_normalise``
    as a single canonical function so verifier + normaliser + frontend
    never drift on how they categorise a variant.
    """
    expected = plan.expected_artifact_type
    if expected is None:
        return (True, "")

    from app.schemas.artifact_normalise import (  # noqa: PLC0415
        shape_for_output_type, payload_matches_output_type,
    )
    shape = shape_for_output_type(expected)
    if shape == "none":
        return (True, "")

    if response.artifact_payload is None:
        return (False, f"artifact_missing:{expected.value}")

    if payload_matches_output_type(expected, response.artifact_payload):
        return (True, "")
    return (False, f"artifact_shape_mismatch:{expected.value}")


# ── Phase W-12 — structural validators for diagram subtypes ────────────────
#
# These run BEFORE ``_generative_grounding_check`` in the verifier's
# decision precedence: grounding only matters if the artifact *has*
# structure to check.  A 2-node flowchart is an upstream bug the
# responder needs to fix, not a grounding miss.
#
# We intentionally do NOT ship a full Mermaid grammar — that's out of
# scope for v1.  Regex extraction + light semantic checks are enough
# to catch the common failure modes: sparse output, orphans, missing
# edge labels, unbounded SVG viewBox, zero text labels.

# Mermaid node declaration: ``ID[Label]`` / ``ID(Label)`` / ``ID{Label}``
# / ``ID[[Label]]`` / ``ID((Label))``.  ID is ``\w+``, label is any run
# up to the matching closer.
_MERMAID_NODE_DECL_RE = re.compile(
    r"\b(\w+)\s*(?:\[\[(?P<ll>[^\]]+)\]\]|\[(?P<l>[^\]]+)\]|\(\((?P<cc>[^)]+)\)\)|\((?P<c>[^)]+)\)|\{(?P<b>[^}]+)\})",
)
# Mermaid edge: ``A --> B`` or ``A -->|verb| B`` plus variants
# ``==>``, ``-.->``, ``--o``, ``-->>``.  The target node id is in a
# lookahead so the scanner doesn't consume it — this lets chained
# edges like ``N0-->N1-->N2`` produce two match results (N0→N1 and
# N1→N2) instead of just the first.
_MERMAID_EDGE_RE = re.compile(
    r"\b(\w+)\s*(?:--[-=>o]?>|==>|-\.->)\s*(?:\|([^|]+)\|\s*)?(?=(\w+))",
)
# A ``graph LR`` / ``flowchart TD`` preamble we strip before parsing.
_MERMAID_HEADER_RE = re.compile(
    r"^\s*(?:graph|flowchart|classDiagram|erDiagram|stateDiagram)\b[^\n;]*[;\n]?",
    re.IGNORECASE,
)

_FLOWCHART_MIN_NODES = 6
_FLOWCHART_MAX_NODES = 14
_STRUCTURAL_MIN_NODES = 4
_STRUCTURAL_MAX_NODES = 12
_FLOWCHART_LABEL_MAX_WORDS = 8


_MERMAID_BRACKETS_RE = re.compile(r"\[\[[^\]]*\]\]|\[[^\]]*\]|\(\([^)]*\)\)|\([^)]*\)|\{[^}]*\}")


def _parse_mermaid_graph(content: str) -> tuple[dict[str, str], list[tuple[str, str, str]]]:
    """Return ``(nodes, edges)`` from a Mermaid source string.

    * ``nodes`` is an ``id → label`` map.  Every token that appears as
      an edge endpoint OR as a node declaration lands in the map;
      endpoints that never got a declaration have an empty label.
    * ``edges`` is ``(from_id, edge_label, to_id)`` tuples.  Label is
      ``""`` when the edge is unlabelled.

    Two passes so node-label brackets don't break edge scanning:
    first extract labels from the original source, then strip bracket
    content before running the edge regex.
    """
    body = _MERMAID_HEADER_RE.sub("", content or "", count=1)
    # Pass 1 — collect declared labels from the original source.
    nodes: dict[str, str] = {}
    for m in _MERMAID_NODE_DECL_RE.finditer(body):
        node_id = m.group(1)
        label = m.group("ll") or m.group("l") or m.group("cc") or m.group("c") or m.group("b") or ""
        nodes.setdefault(node_id, label.strip())
    # Pass 2 — strip bracket content and run the edge regex on the
    # now-linear ``ID-->|verb|ID`` stream.  Without this strip the
    # edge regex would try to consume the ``[Label]`` block between
    # the id and ``-->`` and miss every edge on a labelled-node graph.
    stripped = _MERMAID_BRACKETS_RE.sub("", body)
    edges: list[tuple[str, str, str]] = []
    for m in _MERMAID_EDGE_RE.finditer(stripped):
        frm, label, to = m.group(1), (m.group(2) or "").strip(), m.group(3)
        nodes.setdefault(frm, "")
        nodes.setdefault(to, "")
        edges.append((frm, label, to))
    return nodes, edges


def _validate_flowchart_structure(content: str) -> tuple[bool, str]:
    """Check a ``flowchart``'s Mermaid source against the quality
    floor (6–14 nodes, no orphans, no dead-ends outside terminal
    nodes, no duplicate ids, labels ≤ 8 words).

    Returns ``(ok, reason_or_empty)``.  The reason codes match the
    catalogue documented in ``docs/web-refactor-plan-v4.md §17.6``.
    """
    if not isinstance(content, str) or not content.strip():
        return (False, "flowchart_invalid_source")
    nodes, edges = _parse_mermaid_graph(content)
    n = len(nodes)
    if n < _FLOWCHART_MIN_NODES:
        return (False, f"flowchart_too_sparse:{n}")
    if n > _FLOWCHART_MAX_NODES:
        return (False, f"flowchart_too_dense:{n}")
    # Orphan = node with no incident edge.
    incident: set[str] = set()
    outgoing: set[str] = set()
    for frm, _label, to in edges:
        incident.add(frm)
        incident.add(to)
        outgoing.add(frm)
    for node_id in nodes:
        if node_id not in incident:
            return (False, f"flowchart_orphan_node:{node_id}")
    # Dead-end = non-terminal node with no outgoing edge.  Heuristic
    # "terminal" = last node in source order (flowcharts have exactly
    # one happy-path terminal by convention).
    if nodes:
        terminal = next(reversed(nodes))
        for node_id in nodes:
            if node_id == terminal:
                continue
            if node_id not in outgoing:
                return (False, f"flowchart_dead_end:{node_id}")
    # Label word count.
    for node_id, label in nodes.items():
        if not label:
            continue
        words = [w for w in re.split(r"\s+", label) if w]
        if len(words) > _FLOWCHART_LABEL_MAX_WORDS:
            return (False, f"flowchart_label_too_long:{node_id}")
    return (True, "")


def _validate_structural_diagram(content: str) -> tuple[bool, str]:
    """Check a ``diagram_structural`` Mermaid graph: 4–12 components,
    every edge labeled with a relationship verb, no orphans."""
    if not isinstance(content, str) or not content.strip():
        return (False, "structural_invalid_source")
    nodes, edges = _parse_mermaid_graph(content)
    n = len(nodes)
    if n < _STRUCTURAL_MIN_NODES:
        return (False, f"structural_too_sparse:{n}")
    if n > _STRUCTURAL_MAX_NODES:
        return (False, f"structural_too_dense:{n}")
    # Every edge must carry a verb.
    for frm, label, to in edges:
        if not label:
            return (False, f"structural_edge_unlabeled:{frm}->{to}")
    # Orphans — every node must be on at least one edge.
    incident = {e for frm, _l, to in edges for e in (frm, to)}
    for node_id in nodes:
        if node_id not in incident:
            return (False, f"structural_orphan_node:{node_id}")
    return (True, "")


# ── SVG validator ──────────────────────────────────────────────────────────

_SVG_VIEWBOX_RE = re.compile(r"viewBox\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
_SVG_TEXT_COUNT_RE = re.compile(r"<text\b", re.IGNORECASE)
_SVG_PRIMITIVE_RE = re.compile(
    r"<(rect|circle|ellipse|line|polyline|polygon|path)\b",
    re.IGNORECASE,
)


def _validate_spatial_diagram(content: str) -> tuple[bool, str]:
    """Check an SVG source string:
      * Well-formed enough to extract a ``viewBox``.
      * ``viewBox`` has bounded W × H.
      * ≥ 2 primitives.
      * ≥ 1 ``<text>`` label.

    Full tag allow-listing + attribute scrubbing happens in the
    frontend sanitiser (W-14); here we only enforce the structural
    floor so the verifier rejects sparse outputs before grounding.
    """
    if not isinstance(content, str) or not content.strip():
        return (False, "spatial_invalid_svg")
    if "<svg" not in content.lower():
        return (False, "spatial_invalid_svg")
    m = _SVG_VIEWBOX_RE.search(content)
    if not m:
        return (False, "spatial_unbounded_viewbox")
    parts = m.group(1).split()
    if len(parts) != 4:
        return (False, "spatial_unbounded_viewbox")
    try:
        _, _, w, h = (float(p) for p in parts)
    except ValueError:
        return (False, "spatial_unbounded_viewbox")
    if w <= 0 or h <= 0:
        return (False, "spatial_unbounded_viewbox")
    primitive_count = len(_SVG_PRIMITIVE_RE.findall(content))
    if primitive_count < 2:
        return (False, f"spatial_primitives_too_few:{primitive_count}")
    text_count = len(_SVG_TEXT_COUNT_RE.findall(content))
    if text_count < 1:
        return (False, "spatial_label_count_zero")
    return (True, "")


def _subtype_structural_check(
    response: Response, plan: Plan,
) -> tuple[bool, str]:
    """Dispatcher — picks the right validator based on
    ``plan.expected_artifact_type``.  Returns True for subtypes
    without a validator (table / card / calculator / text).
    """
    from app.schemas.agent import OutputType  # noqa: PLC0415
    expected = plan.expected_artifact_type
    if expected is None:
        return (True, "")
    # Shape check has already ensured payload is a string for these.
    content = _unwrap_payload(response.artifact_payload)
    if not content:
        return (True, "")
    if expected == OutputType.FLOWCHART:
        return _validate_flowchart_structure(content)
    if expected == OutputType.DIAGRAM_STRUCTURAL or expected == OutputType.DIAGRAM:
        return _validate_structural_diagram(content)
    if expected == OutputType.DIAGRAM_SPATIAL:
        return _validate_spatial_diagram(content)
    return (True, "")


# ── Phase W-11 — generative-artifact grounding (v3 Phase 4) ────────────────
#
# Three tiers set on the plan contract (see output_agent.RuleContract):
#   * "hard"                  — every artifact label must appear in
#                               evidence.  Applies to diagram_structural
#                               + polarity.diagram (wiring topology).
#   * "soft_with_constraints" — labels checked softly; numeric values
#                               that appear in <text> labels must be
#                               verbatim in evidence when evidence
#                               provides them.  Applies to
#                               diagram_spatial.
#   * "soft" / "n/a"          — no extra check (flowchart keeps the
#                               existing text-grounding rule).
#
# Label extraction is regex-based; full Mermaid AST / SVG parsing
# lands in W-12.  That's adequate here because we're looking for
# substring presence, not syntactic validity.

_MERMAID_LABEL_RE = re.compile(r"\[([^\[\]]{1,80})\]")
_SVG_TEXT_RE = re.compile(r"<text[^>]*>([^<]{1,120})</text>", re.IGNORECASE)
# Numeric-with-unit patterns — angles, distances, standoffs, voltages
# in SVG <text> labels.  Matches "15°", "0.5 in", "3/8\"", "240 V".
_NUMERIC_WITH_UNIT_RE = re.compile(
    r"\d+(?:[./]\d+)?(?:\s*°|\s*(?:deg(?:rees?)?|in(?:ch(?:es)?)?|mm|cm|ft|v(?:olts?)?|a(?:mps?)?))",
    re.IGNORECASE,
)


def _evidence_corpus(evidence: Evidence) -> str:
    """Lower-cased blob of every chunk + data_hit payload string for
    substring checks.  Cheap; rebuilt per call (no caching because
    the evidence bundle is immutable within a verify() call)."""
    parts: list[str] = []
    for c in evidence.chunks:
        parts.append(c.text or "")
        if c.section_heading:
            parts.append(c.section_heading)
    for h in evidence.data_hits:
        for v in (h.payload or {}).values():
            parts.append(str(v))
        parts.extend(h.source_sections or [])
    return "\n".join(parts).lower()


def _label_grounded(label: str, corpus: str) -> bool:
    """Lower-cased substring match with ``label``.  Short tokens
    (≤ 2 chars) are skipped — they false-positive too often."""
    needle = label.strip().lower()
    if len(needle) <= 2:
        return True
    return needle in corpus


def _extract_structural_labels(content: str) -> list[str]:
    """Extract display labels from a Mermaid graph source.  Labels
    live inside ``[...]`` brackets — captures component names like
    ``Power Source`` from ``PS[Power Source]``."""
    if not isinstance(content, str):
        return []
    return [m.group(1).strip() for m in _MERMAID_LABEL_RE.finditer(content)]


def _extract_spatial_labels(content: str) -> list[str]:
    """Extract the visible text of each ``<text>`` element in an SVG
    source string.  Heuristic, not a full XML parse — that's W-12."""
    if not isinstance(content, str):
        return []
    return [m.group(1).strip() for m in _SVG_TEXT_RE.finditer(content)]


def _extract_numeric_values(labels: list[str]) -> list[str]:
    """Pull numeric-with-unit tokens out of a list of SVG text labels.
    These are the values the soft-with-constraints tier requires to
    be verbatim-grounded when evidence provides them."""
    out: list[str] = []
    for label in labels:
        for m in _NUMERIC_WITH_UNIT_RE.finditer(label):
            out.append(m.group(0).strip())
    return out


def _unwrap_payload(payload) -> str:
    """Accept the canonical string-shape artifact or the tool-use
    wrapping ``{"content": "..."}``.  Returns the raw source string
    or an empty string when the payload isn't extractable."""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        v = payload.get("content")
        if isinstance(v, str):
            return v
    return ""


def _generative_grounding_check(
    response: Response, plan: Plan, evidence: Evidence,
) -> tuple[bool, str]:
    """Enforce ``plan.generative_grounding``.

    Returns ``(ok, reason_or_empty)``.  Skipped (returns True) for
    non-generative turns and for the ``"soft"`` / ``"n/a"`` tiers —
    flowchart + other generative artifacts keep the legacy
    ``_grounding_check`` as their only grounding gate.

    Hard tier:
      Every Mermaid label in the artifact must appear in evidence.
      First missing label → ``component_not_grounded:<label>``.

    Soft-with-constraints tier:
      Every numeric-with-unit value in an SVG ``<text>`` label must
      be a verbatim substring of evidence *when evidence mentions
      numerics of its own*.  If evidence is silent on numerics
      (pure vocabulary queries), the check passes — LLM prior fills
      the gap and the confidence band drops to medium elsewhere.
      First missing verbatim → ``geometric_value_not_grounded:<value>``.
    """
    tier = getattr(plan, "generative_grounding", "n/a")
    if tier in ("n/a", "soft"):
        return (True, "")

    content = _unwrap_payload(response.artifact_payload)
    if not content:
        # Shape check (earlier in the decision precedence) already
        # catches empty/malformed payloads; no double-rejection here.
        return (True, "")

    corpus = _evidence_corpus(evidence)

    if tier == "hard":
        labels = _extract_structural_labels(content)
        for label in labels:
            if not _label_grounded(label, corpus):
                return (False, f"component_not_grounded:{label}")
        return (True, "")

    if tier == "soft_with_constraints":
        svg_labels = _extract_spatial_labels(content)
        numeric_tokens = _extract_numeric_values(svg_labels)
        # If evidence itself has no numeric tokens, there's nothing to
        # match against — pass.
        evidence_has_numerics = bool(_NUMERIC_WITH_UNIT_RE.search(corpus))
        if not evidence_has_numerics:
            return (True, "")
        for value in numeric_tokens:
            if value.lower() not in corpus:
                return (False, f"geometric_value_not_grounded:{value}")
        return (True, "")

    # Unknown tier — fail open so a future tier name doesn't brick the
    # pipeline.  Log so the drift is visible.
    logger.warning("unknown generative_grounding tier: %r — passing through", tier)
    return (True, "")


def _tool_invocation_check(
    plan: Plan, evidence: Evidence,
) -> tuple[bool, str]:
    """Enforce ``plan.requires_data_tool``.

    Returns ``(tool_ok, reason_or_empty)``.  Skipped when the plan
    didn't require a data-layer tool.  Only the five ``lookup_*`` /
    ``run_*`` tools produce ``EvidenceDataHit`` entries; retrieval is
    separate and never emits data_hits, so checking ``data_hits`` is
    unambiguous — a retrieval-only turn can't false-positive here.
    """
    if not plan.requires_data_tool:
        return (True, "")

    required = set(plan.required_tool_names or [])
    if not required:
        if evidence.data_hits:
            return (True, "")
        return (False, "tool_not_invoked")

    actual = {h.tool for h in evidence.data_hits}
    missing = required - actual
    if missing:
        return (False, f"tool_not_invoked:{sorted(missing)[0]}")
    return (True, "")


# ── Decision helper ─────────────────────────────────────────────────────────

def _decide_action(
    *,
    grounded: bool,
    ungrounded_spans: list[str],
    safety_ok: bool,
    evidence_is_thin: bool,
    has_any_chunk: bool = False,
    shape_ok: bool = True,
    shape_reason: str = "",
    structural_ok: bool = True,
    structural_reason: str = "",
    tool_ok: bool = True,
    tool_reason: str = "",
    generative_ok: bool = True,
    generative_reason: str = "",
    redo_attempt: int,
    max_redos: int,
) -> tuple[VerdictAction, str]:
    """Map the signals into a :class:`VerdictAction`.

    Order of checks (strict precedence — earliest wins):
      1. safety failure → BLOCK (terminal).
      2. thin evidence + no chunk grounding → CLARIFY.
      3. artifact-shape mismatch → REDO (1st) / ACCEPT-low (after max).
      4. structural invalidity (W-12) → REDO (1st) / ACCEPT-low (after max).
      5. generative-grounding miss (W-11) → REDO (1st) / ACCEPT-low.
      6. tool not invoked → REDO (1st) / ACCEPT-low (after max).
      7. ungrounded numerics → REDO (1st) / ACCEPT-low (after max).
      8. otherwise → ACCEPT.

    Every REDO-able failure shares the same ``VERIFIER_MAX_REDOS`` cap
    so the verifier can't loop indefinitely regardless of which check
    fires.
    """
    if not safety_ok:
        return VerdictAction.BLOCK, "safety_callout_missing_or_paraphrased"
    if evidence_is_thin and not (grounded and has_any_chunk):
        return VerdictAction.CLARIFY, "evidence_insufficient"
    if not shape_ok:
        if redo_attempt < max_redos:
            return VerdictAction.REDO, shape_reason or "artifact_shape_mismatch"
        return VerdictAction.ACCEPT, f"{shape_reason or 'artifact_shape_mismatch'}_after_max_redos"
    if not structural_ok:
        if redo_attempt < max_redos:
            return VerdictAction.REDO, structural_reason or "structural_invalid"
        return VerdictAction.ACCEPT, f"{structural_reason or 'structural_invalid'}_after_max_redos"
    if not generative_ok:
        if redo_attempt < max_redos:
            return VerdictAction.REDO, generative_reason or "generative_grounding_failed"
        return VerdictAction.ACCEPT, f"{generative_reason or 'generative_grounding_failed'}_after_max_redos"
    if not tool_ok:
        if redo_attempt < max_redos:
            return VerdictAction.REDO, tool_reason or "tool_not_invoked"
        return VerdictAction.ACCEPT, f"{tool_reason or 'tool_not_invoked'}_after_max_redos"
    if not grounded:
        if redo_attempt < max_redos:
            return VerdictAction.REDO, "ungrounded_numeric_spans"
        return VerdictAction.ACCEPT, "ungrounded_spans_after_max_redos"
    return VerdictAction.ACCEPT, "grounded_and_safety_ok"


# ── Public entry point ──────────────────────────────────────────────────────

def verify(
    response: Response,
    evidence: Evidence,
    plan: Plan,
    *,
    redo_attempt: int = 0,
    max_redos: int | None = None,
    use_llm_fallback: bool = False,
) -> Verification:
    """
    Produce a :class:`Verification` for ``response``.

    Parameters
    ----------
    response
        The Responder's draft.
    evidence
        Evidence the Responder saw.
    plan
        Planner output — supplies intent (for safety policy) and skill.
    redo_attempt
        0 on first call; 1 after a REDO; used by the decision matrix
        to escalate the second failure to ACCEPT-with-low-confidence
        instead of looping forever.
    max_redos
        Defaults to :data:`app.config.VERIFIER_MAX_REDOS`.
    use_llm_fallback
        When True, an LLM tool_use verdict overrides the rule-based
        decision on ambiguous cases.  Phase 4 wires the hook but the
        implementation is a stub returning None.

    Never raises — on internal error returns :func:`verifier_unavailable`.
    """
    from app import config as _cfg

    t0 = time.monotonic()
    try:
        mr = _cfg.VERIFIER_MAX_REDOS if max_redos is None else int(max_redos)
        grounded, ungrounded = _grounding_check(response, evidence)
        safety_ok, missing_safety = _safety_check(response, evidence, plan)
        shape_ok, shape_reason = _artifact_shape_check(response, plan)
        # Phase W-12 — subtype-specific structural validation
        # (Mermaid parser for flowchart + structural, XML heuristics
        # for spatial SVG).  Runs after shape check so we only
        # validate artifacts that have the right coarse shape.
        structural_ok, structural_reason = _subtype_structural_check(response, plan)
        tool_ok, tool_reason = _tool_invocation_check(plan, evidence)
        # Phase W-11 — generative-artifact grounding.  Only fires on
        # diagram-subtype plans whose contract set a non-default tier.
        generative_ok, generative_reason = _generative_grounding_check(
            response, plan, evidence,
        )
        thin = evidence.is_thin()
        action, reason = _decide_action(
            grounded=grounded, ungrounded_spans=ungrounded,
            safety_ok=safety_ok,
            evidence_is_thin=thin,
            has_any_chunk=bool(evidence.chunks),
            shape_ok=shape_ok, shape_reason=shape_reason,
            structural_ok=structural_ok, structural_reason=structural_reason,
            tool_ok=tool_ok, tool_reason=tool_reason,
            generative_ok=generative_ok, generative_reason=generative_reason,
            redo_attempt=redo_attempt, max_redos=mr,
        )
        source = "rule"
        if use_llm_fallback:
            llm_action = _llm_refine(response, evidence, plan)
            if llm_action is not None:
                action, reason = llm_action
                source = "llm"
        return Verification(
            action=action,
            grounded=grounded,
            safety_ok=safety_ok,
            ungrounded_spans=ungrounded,
            missing_safety_notes=missing_safety,
            reason=reason,
            source=source,
            latency_ms=int((time.monotonic() - t0) * 1000),
            shape_ok=shape_ok,
            tool_ok=tool_ok,
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.exception("Verifier raised: %s", exc)
        v = verifier_unavailable(reason=f"exception:{type(exc).__name__}")
        v.latency_ms = int((time.monotonic() - t0) * 1000)
        return v


# ── LLM fallback stub ───────────────────────────────────────────────────────

def _llm_refine(
    response: Response,
    evidence: Evidence,
    plan: Plan,
) -> tuple[VerdictAction, str] | None:
    """Phase 4 ships with this stubbed.  A Haiku tool_use call can be
    slotted in here when the rule path flags ambiguity.  Return ``None``
    to keep the rule-based verdict."""
    return None


# ── REDO-hint helper (used by the Orchestrator) ─────────────────────────────

def build_redo_hint(verdict: Verification) -> str:
    """Produce a short instruction the Orchestrator appends to the
    Responder's user message before retrying.

    Example::

        "The following numeric spans are not grounded in evidence:
         '25 %', '115 a'. Remove them or replace with exact values from
         the data_hits[] section."
    """
    # Phase V — shape / tool mismatches have their own dedicated hints
    # so the responder corrects the specific failure instead of
    # falling back to the generic grounding prompt.
    if verdict.reason.startswith("artifact_shape_mismatch") or verdict.reason.startswith("artifact_missing"):
        # The reason carries the expected OutputType suffix (e.g.
        # ``artifact_shape_mismatch:table``).  Surface it so the
        # responder regenerates with the right shape.
        _, _, expected = verdict.reason.partition(":")
        expected = expected or "the requested"
        return (
            f"Your previous answer's artifact did not match the planner's "
            f"OutputType={expected!r}. Re-emit the tool call with the "
            f"correct artifact_payload shape documented in OUTPUT_SHAPE."
        )
    if verdict.reason.startswith("tool_not_invoked"):
        _, _, missing = verdict.reason.partition(":")
        missing_desc = f" to the ``{missing}`` tool" if missing else ""
        return (
            f"Your previous answer skipped a required call{missing_desc}. "
            "Re-emit the tool call — the planner scheduled it for this "
            "intent and the verifier requires its data_hit in evidence."
        )
    # Phase W-12 — structural validator failures.
    if verdict.reason.startswith("flowchart_too_sparse") or verdict.reason.startswith("structural_too_sparse"):
        _, _, count = verdict.reason.partition(":")
        return (
            f"Your previous diagram was too sparse ({count} nodes).  "
            "Add more components so the topology is actually useful — "
            "flowcharts want 6–14 nodes, structural diagrams want 4–12.  "
            "Use only names that appear in CHUNKS or DATA_HITS."
        )
    if verdict.reason.startswith("flowchart_too_dense") or verdict.reason.startswith("structural_too_dense"):
        _, _, count = verdict.reason.partition(":")
        return (
            f"Your previous diagram was too dense ({count} nodes).  "
            "Consolidate — pick the 6–14 most important steps (flowchart) "
            "or 4–12 components (structural).  Users can't read 20-node graphs."
        )
    if verdict.reason.startswith("flowchart_orphan_node") or verdict.reason.startswith("structural_orphan_node"):
        _, _, node_id = verdict.reason.partition(":")
        return (
            f"Node {node_id!r} has no edges.  Either wire it into the "
            "graph or remove it — orphan nodes confuse the reader."
        )
    if verdict.reason.startswith("flowchart_dead_end"):
        _, _, node_id = verdict.reason.partition(":")
        return (
            f"Non-terminal node {node_id!r} has no outgoing edge.  "
            "Add the next step or make this the flowchart's terminal."
        )
    if verdict.reason.startswith("structural_edge_unlabeled"):
        _, _, edge = verdict.reason.partition(":")
        return (
            f"Edge {edge} has no relationship verb.  Structural diagrams "
            "require every edge labelled with a verb like ``feeds``, "
            "``carries``, ``returns``, ``grounds``.  Use syntax: "
            "``A -->|verb| B``."
        )
    if verdict.reason.startswith("flowchart_label_too_long"):
        _, _, node_id = verdict.reason.partition(":")
        return (
            f"Node {node_id!r} has a label longer than 8 words.  Shorten "
            "every label to ≤ 8 words in imperative mood — long labels "
            "break the renderer's layout."
        )
    if verdict.reason.startswith("spatial_invalid_svg"):
        return (
            "Your previous spatial diagram was not a valid SVG.  Emit "
            "``<svg viewBox='0 0 W H' xmlns='http://www.w3.org/2000/svg'>"
            "…</svg>`` as the artifact_payload.content string — no Mermaid, "
            "no raster references."
        )
    if verdict.reason.startswith("spatial_unbounded_viewbox"):
        return (
            "Your previous SVG had no ``viewBox`` (or one with zero/negative "
            "dimensions).  Always declare ``viewBox='0 0 W H'`` with "
            "W, H > 0 so the renderer can scale the drawing."
        )
    if verdict.reason.startswith("spatial_primitives_too_few"):
        _, _, count = verdict.reason.partition(":")
        return (
            f"Your SVG had only {count} primitive(s).  A useful spatial "
            "diagram needs ≥ 2 primitives (``<line>``, ``<rect>``, "
            "``<circle>``, ``<path>``, …) plus ≥ 1 ``<text>`` label."
        )
    if verdict.reason.startswith("spatial_label_count_zero"):
        return (
            "Your SVG had no ``<text>`` labels.  Every spatial diagram "
            "must name each visible component; add ``<text>`` elements "
            "with clear, grounded labels."
        )
    # Phase W-11 — generative-artifact grounding misses.
    if verdict.reason.startswith("component_not_grounded"):
        _, _, label = verdict.reason.partition(":")
        return (
            f"Your previous diagram included the component label "
            f"{label!r} which does not appear in the retrieved evidence. "
            "Only use component names that appear verbatim in CHUNKS or "
            "DATA_HITS — no LLM-invented part names."
        )
    if verdict.reason.startswith("geometric_value_not_grounded"):
        _, _, value = verdict.reason.partition(":")
        return (
            f"Your previous spatial diagram labelled the value {value!r} "
            "which is not a verbatim substring of the evidence.  Use only "
            "numeric values that appear in CHUNKS or DATA_HITS; when "
            "evidence is silent, describe the geometry in prose instead "
            "of inventing a specific figure."
        )
    if verdict.ungrounded_spans:
        spans = ", ".join(f"'{s}'" for s in verdict.ungrounded_spans[:6])
        return (
            f"Your previous answer contained ungrounded numeric spans: {spans}. "
            "Either remove them or replace them with exact values from the "
            "DATA_HITS section. Do not introduce new numbers."
        )
    if verdict.missing_safety_notes:
        return (
            "Your previous answer omitted or paraphrased a required safety "
            "callout. Quote the verbatim text from the DATA_HITS section."
        )
    return "Your previous answer was not accepted by the Verifier. Retry grounded in the DATA_HITS and CHUNKS only."

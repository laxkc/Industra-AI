"""Flowchart-mode detection and tag-aware retry-hint builder for the
Mermaid normaliser fallback path."""
from __future__ import annotations


# Keyword sets for flowchart-mode detection.  ``overview`` keywords win
# when both fire — broader requests should default to the safer (smaller)
# cap; the user can always drill in via a follow-up.
_OVERVIEW_KEYWORDS: tuple[str, ...] = (
    "all symptoms", "all troubleshooting", "every symptom", "every problem",
    "complete troubleshooting", "all categories", "all issues",
    "overview", "high level", "high-level", "summary",
)


def _detect_flowchart_mode(question: str) -> str:
    """Return ``"overview"`` for broad flowchart requests, ``"drill_down"``
    otherwise.  Used to pick the node-count cap the normaliser enforces."""
    q = (question or "").lower()
    if any(kw in q for kw in _OVERVIEW_KEYWORDS):
        return "overview"
    return "drill_down"


def _mermaid_retry_hint(repair_tags: list[str]) -> str:
    """Build a tag-aware hint for the widen-retry on flowchart intent.
    Different repair tags mean different LLM mistakes — the apostrophe
    hint won't help with a too-many-nodes failure."""
    base = (
        "\n\nIMPORTANT: the previous Mermaid flowchart was rejected by "
        "the backend normaliser. Fix the specific problem(s) below."
    )
    bullets: list[str] = []
    if any(t.startswith("unrecoverable:too_many_nodes") for t in repair_tags):
        bullets.append(
            "- Too many nodes. Cap is 14 for drill-down (single symptom) "
            "or 10 for overview (all symptoms). Summarise — do not "
            "expand every leaf. For overview mode, emit ONE first-check "
            "leaf per category, not a full diagnosis tree."
        )
    if any(t.startswith("unrecoverable:forbidden_shape") for t in repair_tags):
        bullets.append(
            "- Forbidden shape used. Use ONLY plain ``[label]`` / "
            "``{label}`` / ``(label)``. Do NOT use stadium ``([\"...\"])``, "
            "double-circle ``((...))``, or asymmetric ``>...]``."
        )
    if any(t.startswith("unrecoverable:dangling_reference") for t in repair_tags):
        bullets.append(
            "- A node id appeared as an edge target but was never "
            "declared. Every node referenced on the right side of an "
            "edge must be defined as its own line OR inline as "
            "``target[\"label\"]`` after the arrow."
        )
    if any(t.startswith("unrecoverable:duplicate_id") for t in repair_tags):
        bullets.append(
            "- Duplicate node id used in two declarations. Pick unique "
            "ids."
        )
    if any(t.startswith("escaped_label") or t.startswith("replaced_label") for t in repair_tags):
        bullets.append(
            "- Labels contained apostrophes / quotes / pipes that broke "
            "the lexer. Use ``do not`` instead of ``don't``; rephrase "
            "possessives (``Bird's Nest`` → ``Bird Nest``); replace "
            "any ``|`` inside labels with ``/``."
        )
    if not bullets:
        # Fall-through hint when none of the structured tags fired.
        bullets.append(
            "- Reduce labels under 60 characters; use plain shapes; "
            "avoid apostrophes and quotes inside labels."
        )
    return base + "\n" + "\n".join(bullets)

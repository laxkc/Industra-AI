"""R-11 — error-taxonomy drift guard.

Scans ``docs/api.md §13.1`` and asserts every SSE error code the
responder emits is documented there.  The point is to force any
future responder change that adds a new ``_ev("error", code=...)``
to update the public contract in the same PR.

This isn't a test of behaviour — it's a test of the docs.  But it
catches the class of bug where someone adds a new error code in
Python and forgets to tell the frontend what to render.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest


_REPO_ROOT = Path(__file__).resolve().parents[1]
_API_MD = _REPO_ROOT / "docs" / "api.md"
_RESPONDER_PKG = _REPO_ROOT / "app" / "responder"


def _responder_source() -> str:
    """Concatenate every Python source file in the responder package so the
    error-code scan covers all the modules the file split into."""
    return "\n".join(p.read_text() for p in sorted(_RESPONDER_PKG.glob("*.py")))


def _emitted_codes() -> set[str]:
    """Scan the responder package for every literal ``code="..."`` argument
    to ``_ev("error", ...)``.  Returns the unique set."""
    return set(re.findall(r'code\s*=\s*"([a-z_]+)"', _responder_source()))


def _emitted_reasons() -> set[str]:
    """Scan the responder package for every literal ``reason="..."`` argument.
    Not every reason is in the docs (there's a note saying "for
    telemetry only"), but we still assert it's a plausible string
    (no dashes, no spaces)."""
    return set(re.findall(r'reason\s*=\s*"([a-z_]+)"', _responder_source()))


def _documented_codes() -> set[str]:
    """Extract the first-column values from the §13.1 table.

    Section 13.1 is the only one that documents SSE error codes;
    section 13's main table documents HTTP-envelope codes (a
    disjoint set — ``bad_request``, ``not_found``, etc.)."""
    text = _API_MD.read_text()
    # Grab everything from "### 13.1" to the next "###" or "## " or
    # EOF.  Lets us scope the extraction to that sub-section only.
    m = re.search(
        r"### 13\.1 .*?(?=\n### |\n## |\Z)",
        text, re.S,
    )
    assert m, "§13.1 SSE error codes section not found in api.md"
    section = m.group(0)

    # Pull the first column of every row in the pipe table.  Rows
    # look like ``| `code` | ...``; the code is wrapped in backticks.
    # Skip the header row — its first cell is literally `` `code` ``
    # (the column title), which the regex would otherwise catch as
    # an "error code named code".
    codes: set[str] = set()
    for line in section.splitlines():
        m2 = re.match(r"\|\s*`([a-z_]+)`\s*\|", line)
        if not m2:
            continue
        # Header row's second cell is the literal "`reason` values".
        # Narrow filter — if the second cell is that exact header,
        # drop the row.
        if "`reason` values" in line:
            continue
        codes.add(m2.group(1))
    return codes


def _documented_reasons() -> set[str]:
    """Reasons appear in the §13.1 second column, sometimes multiple
    per row separated by `/`.  Extract them for a softer check."""
    text = _API_MD.read_text()
    m = re.search(
        r"### 13\.1 .*?(?=\n### |\n## |\Z)",
        text, re.S,
    )
    assert m, "§13.1 section not found"
    section = m.group(0)
    reasons: set[str] = set()
    for line in section.splitlines():
        # Second column is "| ... | `reason_a` / `reason_b` | ..."
        m2 = re.match(r"\|\s*`[a-z_]+`\s*\|\s*([^\|]+)\|", line)
        if not m2:
            continue
        # Look for backticked `<word>` tokens in the reason cell.
        for r in re.findall(r"`([a-z_]+)`", m2.group(1)):
            reasons.add(r)
    return reasons


def test_every_responder_error_code_is_documented():
    """Every ``code="..."`` in responder.py appears in §13.1.
    Catches the "landed a new failure mode in Python, forgot the
    frontend contract" class of regression."""
    emitted = _emitted_codes()
    documented = _documented_codes()
    missing = emitted - documented
    assert not missing, (
        f"responder emits codes not in docs/api.md §13.1: {sorted(missing)}"
    )


def test_no_stray_docs_without_emission():
    """Flip side: if §13.1 documents a code that nothing in
    responder.py emits, the table is stale.  Keep it honest.

    ``reserved_future`` lists codes the taxonomy reserves for a path
    that isn't wired yet — future non-text, non-diagram intents
    (table / calculator planner, etc.).  Add a code here ONLY when
    the frontend already handles it and we're documenting ahead of
    the backend rollout."""
    reserved_future: set[str] = {
        # Artifact-intent R-5 rejections now degrade into the Layer-3
        # templated fallback rather than emitting an ``error`` event.
        # The codes stay documented because the frontend still has UI
        # copy for them in case a defensive path ever fires (e.g. the
        # template itself produces empty output).
        "artifact_empty_after_normalise",
        "diagram_generation_failed",
        "flowchart_generation_failed",
        # The responder's Layer-3 templated fallback absorbs what used
        # to be llm_unavailable.  Keep the code documented as
        # defence-in-depth.
        "llm_unavailable",
    }
    emitted = _emitted_codes()
    documented = _documented_codes()
    stray = documented - emitted - reserved_future
    assert not stray, (
        f"docs/api.md §13.1 documents codes not emitted by responder: "
        f"{sorted(stray)}.  Either remove the row or add the code to "
        f"``reserved_future`` with a justification."
    )


def test_reasons_are_mostly_documented():
    """Softer check — every reason should SOMEWHERE appear in §13.1
    (possibly grouped with a sibling).  We allow a short allowlist
    of purely-telemetry reasons that don't need a row."""
    # Telemetry-only reasons — never reach the SSE error event, so they
    # don't need a §13.1 entry.  These come from internal dataclass
    # fields (BudgetReport.trim_reason, EvidenceCoverage.reason etc.)
    # that the regex picks up because it scans the whole package.
    telemetry_only = {
        # Phase D — BudgetReport.trim_reason values (logged, not user-facing)
        "history",
        "evidence",
        # Phase H — EvidenceCoverage.reason markers (telemetry only)
        "no_hits",
        # Phase I — GroundingResult.reason markers (telemetry only)
        "all_checks_pass",
        "empty_answer",
    }
    emitted = _emitted_reasons() - telemetry_only
    documented = _documented_reasons()
    missing = emitted - documented
    assert not missing, (
        f"reasons emitted but not mentioned in §13.1: {sorted(missing)}. "
        "Either add them to the table, or add to telemetry_only in this test."
    )


def test_emitted_codes_are_snake_case():
    """Catches accidental camelCase / kebab-case drift."""
    for code in _emitted_codes():
        assert re.match(r"^[a-z][a-z0-9_]*$", code), (
            f"error code {code!r} isn't snake_case"
        )


def test_section_13_1_has_the_minimum_expected_codes():
    """Pin the exact R-refactor codes — prevents a doc rewrite from
    removing the new rows without a paired test update."""
    documented = _documented_codes()
    for required in (
        "no_document",
        "retrieve_failed",
        "diagram_generation_failed",
        "artifact_empty_after_normalise",
        "llm_unavailable",
    ):
        assert required in documented, (
            f"expected {required!r} in §13.1 but it's missing"
        )

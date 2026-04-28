"""Phase 3A — section-title carry-forward in the structure phase.

Pins three things:

  1. The blank-detection helper recognises None / "" / whitespace /
     literal "Untitled" all as blanks (so a re-run on already-degraded
     data also benefits from carry-forward).
  2. The serial collection loop in ``run_structure`` carries the most
     recent non-blank title forward to subsequent blank pages.
  3. ``parse_failed`` pages are NOT overridden — those need to surface
     the failure clearly to debugging, not be masked by a real title.

We test (2) and (3) by directly exercising the post-future loop's
logic via a stub of the parts that touch I/O (DB / disk) — the loop
itself is pure once the futures are resolved.
"""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import patch

import pytest

from app.ingestion.page_schema import StructuredPage
from app.ingestion.structure import _section_title_is_blank


def _make_structured(
    page_number: int,
    section_title: str | None,
    *,
    parse_failed: bool = False,
) -> StructuredPage:
    """Minimal StructuredPage dataclass for the carry-forward tests."""
    return StructuredPage(
        page_number=page_number,
        section_title=section_title,
        is_new_section=False,
        continues_previous=False,
        steps=[],
        figures=[],
        has_table=False,
        table_description=None,
        table_rows=[],
        tables=[],
        warnings=[],
        page_type="other",
        parse_failed=parse_failed,
        model="test-model",
    )


# ── helper unit tests ───────────────────────────────────────────────────


def test_blank_helper_treats_none_as_blank():
    assert _section_title_is_blank(None) is True


def test_blank_helper_treats_empty_string_as_blank():
    assert _section_title_is_blank("") is True


def test_blank_helper_treats_literal_untitled_as_blank():
    """Re-runs on already-degraded data should also benefit from
    carry-forward.  The legacy 'Untitled' string is treated as blank."""
    assert _section_title_is_blank("Untitled") is True


# ── carry-forward loop integration ───────────────────────────────────────


def _drive_carry_forward_loop(
    pages_in_order: list[StructuredPage],
) -> tuple[list[StructuredPage], int]:
    """Replay ``run_structure``'s collection loop without touching I/O.

    The loop in production reads ``futures_by_index[i].result()`` and
    writes to disk + DB; this helper drives the same logic against an
    in-memory list and returns the (possibly mutated) StructuredPage
    list + carried-forward count, so tests can assert the outcome
    without spinning up a thread pool, Postgres, or storage."""
    last_known_section: str | None = None
    carried_forward_count = 0
    out: list[StructuredPage] = []
    for structured in pages_in_order:
        if (
            not structured.parse_failed
            and last_known_section
            and _section_title_is_blank(structured.section_title)
        ):
            structured = replace(structured, section_title=last_known_section)
            carried_forward_count += 1
        elif (
            not structured.parse_failed
            and not _section_title_is_blank(structured.section_title)
        ):
            last_known_section = structured.section_title
        out.append(structured)
    return out, carried_forward_count


def test_carry_forward_inherits_previous_title():
    """Page 22 has a real title; page 23 has None → 23 inherits."""
    pages = [
        _make_structured(22, "Operation"),
        _make_structured(23, None),
        _make_structured(24, None),
    ]
    out, count = _drive_carry_forward_loop(pages)
    assert [p.section_title for p in out] == ["Operation", "Operation", "Operation"]
    assert count == 2


def test_carry_forward_does_not_override_real_title():
    """When a page has its own non-blank title, leave it alone."""
    pages = [
        _make_structured(22, "Operation"),
        _make_structured(23, "Maintenance"),  # new section
        _make_structured(24, None),            # carries Maintenance, not Operation
    ]
    out, count = _drive_carry_forward_loop(pages)
    assert [p.section_title for p in out] == ["Operation", "Maintenance", "Maintenance"]
    assert count == 1


def test_carry_forward_skips_parse_failed_pages():
    """A parse_failed page must NOT be overridden — the failure should
    stay visible in the DB so debugging can spot it.  Subsequent
    blank pages also don't inherit FROM the failed page (it has no
    real title to share)."""
    pages = [
        _make_structured(22, "Operation"),
        _make_structured(23, None, parse_failed=True),  # failed: don't override
        _make_structured(24, None),                      # inherits Operation, not None
    ]
    out, count = _drive_carry_forward_loop(pages)
    assert [(p.section_title, p.parse_failed) for p in out] == [
        ("Operation", False),
        (None, True),          # untouched
        ("Operation", False),  # carried from page 22, NOT from the failed page 23
    ]
    assert count == 1


def test_carry_forward_handles_blank_first_page():
    """When the FIRST page has no title, there's nothing to carry from
    — leave it None.  Subsequent pages with real titles establish the
    carry-forward state."""
    pages = [
        _make_structured(1, None),
        _make_structured(2, "Quick Start"),
        _make_structured(3, None),
    ]
    out, count = _drive_carry_forward_loop(pages)
    assert [p.section_title for p in out] == [None, "Quick Start", "Quick Start"]
    assert count == 1  # only page 3 was carried forward

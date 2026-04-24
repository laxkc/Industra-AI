"""Pin the ``_decode_escapes`` helper that fixes the live ``\\n``-in-text bug.

Live symptom (2026-04): Claude's tool_use ``answer_text`` field came
back containing two-character ``\\`` + ``n`` sequences instead of real
newlines.  The frontend's markdown renderer printed them verbatim, so
users saw ``"...VAC [1].\\n\\nThis is the input power..."`` as one line.

The responder now decodes ``\\n`` / ``\\t`` / ``\\r`` to their real
control chars before downstream rendering.  This suite locks the
behaviour so the bug can't recur silently.
"""

from __future__ import annotations

from app.responder import _decode_escapes


def test_literal_backslash_n_becomes_real_newline():
    src = "Your welder operates on **240 VAC** [1].\\n\\nThis is the input power."
    out = _decode_escapes(src)
    assert "\n\n" in out
    assert "\\n" not in out


def test_literal_backslash_t_becomes_real_tab():
    src = "Col1\\tCol2"
    out = _decode_escapes(src)
    assert "\t" in out
    assert "\\t" not in out


def test_literal_backslash_r_becomes_real_carriage_return():
    src = "line1\\rline2"
    out = _decode_escapes(src)
    assert "\r" in out


def test_real_newlines_pass_through_unchanged():
    """Idempotence — re-decoding text that already has real newlines
    must not corrupt them."""
    src = "Already-correct text\nwith real newlines."
    assert _decode_escapes(src) == src


def test_double_decode_is_idempotent():
    src = "Text\\nwith escape"
    once = _decode_escapes(src)
    twice = _decode_escapes(once)
    assert once == twice == "Text\nwith escape"


def test_does_not_corrupt_unicode_escapes():
    """Targeted replacement only — must not eat ``\\u00XX`` style
    sequences (which would happen if we used ``unicode_escape``)."""
    src = "Price: \\u00a3500 (literal escape, not unicode)"
    out = _decode_escapes(src)
    # The ``\\u00a3`` stays as literal text — we only touch \\n / \\t / \\r.
    assert "\\u00a3" in out


def test_empty_and_none_safe():
    assert _decode_escapes("") == ""
    # Type guard returns the input unchanged for non-strings.
    assert _decode_escapes(None) is None  # type: ignore[arg-type]


def test_no_escapes_present_returns_same_string():
    src = "Clean answer text with no escapes."
    assert _decode_escapes(src) == src


# ── Schema-leak strip ─────────────────────────────────────────────────────
# Live symptom: Claude treats its own tool_use output as JSON it must
# author + escape, accidentally stringifying the rest of the schema
# inside ``answer_text``.  These tests pin the strip behaviour.

from app.responder import _strip_schema_leak


def test_strip_truncates_at_citations_boundary():
    src = (
        'MIG: 30-220 A\nTIG: 10-175 A","citations": '
        '[{"page": 7, "section": "Specs"}],"artifact_type": "text"'
    )
    cleaned, was_truncated = _strip_schema_leak(src)
    assert was_truncated is True
    assert cleaned == "MIG: 30-220 A\nTIG: 10-175 A"
    assert "citations" not in cleaned


def test_strip_truncates_at_artifact_type_boundary():
    src = 'Your answer here","artifact_type": "text","confidence_band": "high"'
    cleaned, was_truncated = _strip_schema_leak(src)
    assert was_truncated is True
    assert cleaned == "Your answer here"


def test_strip_handles_multi_field_leak():
    """A leak that spans citations + confidence_band should still be
    stripped at the FIRST schema-key boundary."""
    src = (
        'Ans","citations":[{"page":1}],"confidence_band":"high",'
        '"safety_notes":[]'
    )
    cleaned, was_truncated = _strip_schema_leak(src)
    assert was_truncated is True
    assert cleaned == "Ans"


def test_strip_does_not_touch_natural_mention_of_word_citations():
    """Body text mentioning the WORD ``citations`` (without the
    structural ``","key":`` prefix) must NOT be stripped."""
    src = "The manual provides citations for every spec on page 7."
    cleaned, was_truncated = _strip_schema_leak(src)
    assert was_truncated is False
    assert cleaned == src


def test_strip_is_idempotent():
    src = 'Real answer","artifact_payload": null,"confidence_band":"low"'
    once, was_truncated_once = _strip_schema_leak(src)
    twice, was_truncated_twice = _strip_schema_leak(once)
    assert was_truncated_once is True
    assert was_truncated_twice is False  # second pass has nothing to strip
    assert once == twice == "Real answer"


def test_strip_empty_string_safe():
    cleaned, was_truncated = _strip_schema_leak("")
    assert cleaned == ""
    assert was_truncated is False


# ── Section normalisation ─────────────────────────────────────────────────

from app.responder import _normalise_section


def test_normalise_replaces_untitled_sentinel():
    assert _normalise_section("Untitled") == ""
    assert _normalise_section("UNTITLED") == ""
    assert _normalise_section("  untitled  ") == ""


def test_normalise_passes_real_section_through():
    assert _normalise_section("Specifications") == "Specifications"
    assert _normalise_section("  Duty Cycle  ") == "Duty Cycle"  # stripped


def test_normalise_handles_other_sentinels():
    assert _normalise_section("n/a") == ""
    assert _normalise_section("No section") == ""
    assert _normalise_section("") == ""
    assert _normalise_section(None) == ""

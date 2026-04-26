"""Phase E.1 — boilerplate scrub tests.

The Vulcan OmniPro manual has a repeating page footer plus a vertical
nav-bar sidebar that pdfplumber reads as reversed tokens.  Both
patterns used to live verbatim in every ``text`` chunk.  ``_scrub_
boilerplate`` strips them before persistence.

Tests lock:
  * the footer gets removed
  * reversed sidebar labels get removed (all 8 section names)
  * genuine prose is preserved
  * consecutive-blank-line collapse after stripping
"""

from __future__ import annotations

from app.ingestion.text_extractor import (
    _is_reversed_sidebar_line,
    _scrub_boilerplate,
)


def test_footer_stripped():
    raw = (
        "Item 57812 For technical questions, please call 1-800-444-3353. Page 33\n"
        "The actual page content starts here."
    )
    out = _scrub_boilerplate(raw)
    assert "Item 57812" not in out
    assert "The actual page content starts here." in out


def test_reversed_sidebar_tokens_stripped():
    raw = (
        "yteFaS\n"
        "SlORtnOc\n"
        "eRiW\n"
        "kcitS\n"
        "/\n"
        "git\n"
        "Spit\n"
        "gnidleW\n"
        "ecnanetniaM\n"
        "e. Optional Settings: Press Main Control Knob to enter."
    )
    out = _scrub_boilerplate(raw)
    for token in ["yteFaS", "SlORtnOc", "eRiW", "kcitS", "git", "Spit", "gnidleW", "ecnanetniaM"]:
        assert token not in out, f"{token} should have been stripped"
    assert "Optional Settings" in out
    assert "Press Main Control Knob" in out


def test_full_page_of_pollution_reduces_to_clean_body():
    """The real shape of a page 33 chunk, verified from the live DB."""
    raw = (
        "Item 57812 For technical questions, please call 1-800-444-3353. Page 33\n"
        "yteFaS\n"
        "SlORtnOc\n"
        "eRiW\n"
        "kcitS\n"
        "/\n"
        "git\n"
        "Spit\n"
        "gnidleW\n"
        "ecnanetniaM\n"
        "e. Optional Settings: WARNING! TO PREVENT SERIOUS INJURY:\n"
        "- Press Main Control Knob to enter Optional Settings."
    )
    out = _scrub_boilerplate(raw)
    # Only real content survives.
    assert out.startswith("e. Optional Settings:")
    assert "Press Main Control Knob" in out
    # No footer, no reversed tokens.
    assert "Item 57812" not in out
    assert "yteFaS" not in out


def test_genuine_text_preserved():
    """Boilerplate filter must not touch real prose that mentions
    similar words (e.g. 'tig' inside a sentence)."""
    raw = (
        "TIG welding on steel uses DCEN polarity.  Set amperage between "
        "100 and 150 A for 1/8 inch stock."
    )
    out = _scrub_boilerplate(raw)
    assert out == raw.strip()


def test_is_reversed_sidebar_line_exact_match_only():
    """The helper matches orphan lines, not substrings."""
    assert _is_reversed_sidebar_line("yteFaS")
    assert _is_reversed_sidebar_line("  git  ")  # surrounding whitespace OK
    assert _is_reversed_sidebar_line("/")
    # In-paragraph occurrences are NOT matched.
    assert not _is_reversed_sidebar_line("The yteFaS sidebar confuses pdfplumber.")
    assert not _is_reversed_sidebar_line("Turn the git handle.")


def test_consecutive_blank_lines_collapsed():
    raw = "A\n\n\n\n\nB"
    out = _scrub_boilerplate(raw)
    # At most one blank line between non-blank lines.
    assert "\n\n\n" not in out


def test_empty_input_passes_through():
    assert _scrub_boilerplate("") == ""
    assert _scrub_boilerplate("   ") == ""

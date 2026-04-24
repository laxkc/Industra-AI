"""Backend SVG normaliser — tiered repair tests.

The normaliser is the authoritative XML-validation layer for
LLM-emitted SVG.  Every tier (preprocess → strict parse → HTML
fallback → structural gate → allow-list scrub) has dedicated
coverage.  Regressions here mean malformed SVG reaches the frontend
and the user sees a tombstone — keep these tests tight.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from app.svg_normaliser import normalise_svg


def _well_formed(body: str = "") -> str:
    return (
        "<svg viewBox='0 0 400 300' xmlns='http://www.w3.org/2000/svg'>"
        "<rect x='10' y='10' width='20' height='20' fill='gray'/>"
        "<line x1='0' y1='250' x2='400' y2='250' stroke='black'/>"
        "<text x='20' y='280'>Workpiece</text>"
        f"{body}</svg>"
    )


# ── Tier 1 — preprocessing ─────────────────────────────────────────────────

class TestBareAmpersand:
    """Claude's most common tic — bare ``&`` in ``<text>`` content."""

    def test_single_bare_amp_is_escaped(self):
        src = (
            "<svg viewBox='0 0 100 100' xmlns='http://www.w3.org/2000/svg'>"
            "<rect x='0' y='0' width='10' height='10'/>"
            "<line x1='0' y1='0' x2='10' y2='10'/>"
            "<text>A & B</text></svg>"
        )
        cleaned, tags = normalise_svg(src)
        assert "escaped_bare_ampersand" in tags
        assert cleaned
        root = ET.fromstring(cleaned)
        texts = [e.text for e in root.iter() if e.tag.endswith("text")]
        assert "A & B" in texts

    def test_already_encoded_ampersand_passes_through(self):
        """Idempotent: ``&amp;`` stays ``&amp;``, no double-encoding."""
        src = _well_formed("<text>A &amp; B</text>")
        cleaned, tags = normalise_svg(src)
        assert "escaped_bare_ampersand" not in tags
        assert cleaned
        assert "&amp;amp;" not in cleaned


class TestNamedHtmlEntities:
    """Claude also emits ``&nbsp;``, ``&copy;`` — strict XML rejects."""

    def test_nbsp_rewritten_to_numeric(self):
        src = (
            "<svg viewBox='0 0 100 100' xmlns='http://www.w3.org/2000/svg'>"
            "<rect x='0' y='0' width='10' height='10'/>"
            "<line x1='0' y1='0' x2='10' y2='10'/>"
            "<text>a&nbsp;b&copy;c</text></svg>"
        )
        cleaned, tags = normalise_svg(src)
        assert "rewrote_html_entity" in tags
        assert cleaned
        root = ET.fromstring(cleaned)
        text_val = next(e.text for e in root.iter() if e.tag.endswith("text"))
        # ``&nbsp;`` → U+00A0, ``&copy;`` → U+00A9.
        assert "\u00a0" in text_val
        assert "\u00a9" in text_val


class TestStripFences:
    """Claude occasionally wraps its SVG in ``` ```svg ... ``` ```."""

    def test_svg_fence_extracted(self):
        src = "```svg\n" + _well_formed() + "\n```"
        cleaned, tags = normalise_svg(src)
        assert "stripped_fences" in tags
        assert cleaned
        ET.fromstring(cleaned)  # no raise


class TestStripBom:
    def test_bom_prefix_removed(self):
        src = "\ufeff" + _well_formed()
        cleaned, tags = normalise_svg(src)
        assert "stripped_bom" in tags
        assert cleaned


class TestStripProse:
    def test_leading_and_trailing_prose_dropped(self):
        src = "Here's the diagram: " + _well_formed() + " (let me know)"
        cleaned, tags = normalise_svg(src)
        assert "stripped_prose" in tags
        assert cleaned


# ── Tier 2 — strict XML parse (happy path) ─────────────────────────────────

class TestValidSvgPassthrough:
    def test_well_formed_svg_produces_no_repair_tags(self):
        cleaned, tags = normalise_svg(_well_formed())
        # No repair tags for a well-formed input — only allow-list scrub
        # tags (which should also be empty for a clean input).
        assert "escaped_bare_ampersand" not in tags
        assert "html_fallback_used" not in tags
        assert "unrecoverable" not in tags
        assert cleaned


# ── Tier 3 — HTML-lenient fallback ─────────────────────────────────────────

class TestBareLessThanInText:
    """Bare ``<`` inside ``<text>`` breaks strict XML; HTML fallback
    handles it."""

    def test_bare_lt_via_html_fallback(self):
        src = (
            "<svg viewBox='0 0 100 100' xmlns='http://www.w3.org/2000/svg'>"
            "<rect x='0' y='0' width='10' height='10'/>"
            "<line x1='0' y1='0' x2='10' y2='10'/>"
            "<text>voltage < 240V</text></svg>"
        )
        cleaned, tags = normalise_svg(src)
        assert "html_fallback_used" in tags
        assert cleaned
        # Re-parse with strict XML to confirm the repair.
        ET.fromstring(cleaned)


class TestUnclosedTag:
    def test_unclosed_rect_via_html_fallback(self):
        src = (
            "<svg viewBox='0 0 100 100' xmlns='http://www.w3.org/2000/svg'>"
            "<rect x='0' y='0' width='10' height='10'>"   # NOT self-closed
            "<circle cx='5' cy='5' r='2'/>"
            "<text>hi</text></svg>"
        )
        cleaned, tags = normalise_svg(src)
        # Strict XML fails → HTML fallback runs.
        assert "html_fallback_used" in tags
        assert cleaned
        ET.fromstring(cleaned)


class TestAttributeCasePreservedThroughFallback:
    """HTML parsing lowercases all attrs; the case-canonicaliser must
    restore ``viewBox`` (and friends) before reserialising."""

    def test_viewbox_restored_after_fallback(self):
        # Force fallback by including a bare ``<`` in text.
        src = (
            "<svg viewBox='0 0 400 300' xmlns='http://www.w3.org/2000/svg' "
            "preserveAspectRatio='xMidYMid meet'>"
            "<rect x='0' y='0' width='10' height='10'/>"
            "<marker id='m' refX='5' refY='5' markerWidth='6' markerHeight='6'>"
            "<polygon points='0,0 5,2 0,4'/></marker>"
            "<line x1='0' y1='0' x2='10' y2='10'/>"
            "<text>voltage < 240V</text></svg>"
        )
        cleaned, tags = normalise_svg(src)
        assert "html_fallback_used" in tags
        # viewBox case survives the round-trip.
        assert "viewBox=" in cleaned
        assert "viewbox=" not in cleaned
        assert "preserveAspectRatio" in cleaned
        assert "refX" in cleaned
        assert "markerWidth" in cleaned


# ── Tier 4 — structural gate ───────────────────────────────────────────────

class TestStructuralGate:
    def test_missing_viewbox_is_unrecoverable(self):
        src = (
            "<svg xmlns='http://www.w3.org/2000/svg'>"
            "<rect x='0' y='0' width='10' height='10'/>"
            "<line x1='0' y1='0' x2='10' y2='10'/>"
            "<text>hi</text></svg>"
        )
        cleaned, tags = normalise_svg(src)
        assert cleaned == ""
        assert any("missing_viewbox" in t for t in tags)

    def test_zero_dim_viewbox_rejected(self):
        src = (
            "<svg viewBox='0 0 0 100' xmlns='http://www.w3.org/2000/svg'>"
            "<rect x='0' y='0' width='10' height='10'/>"
            "<line x1='0' y1='0' x2='10' y2='10'/>"
            "<text>hi</text></svg>"
        )
        cleaned, tags = normalise_svg(src)
        assert cleaned == ""
        assert any("unbounded_viewbox" in t for t in tags)

    def test_insufficient_primitives_rejected(self):
        # One primitive only — below the >=2 threshold.
        src = (
            "<svg viewBox='0 0 100 100' xmlns='http://www.w3.org/2000/svg'>"
            "<rect x='0' y='0' width='10' height='10'/>"
            "<text>hi</text></svg>"
        )
        cleaned, tags = normalise_svg(src)
        assert cleaned == ""
        assert any("insufficient_primitives" in t for t in tags)

    def test_missing_text_label_rejected(self):
        src = (
            "<svg viewBox='0 0 100 100' xmlns='http://www.w3.org/2000/svg'>"
            "<rect x='0' y='0' width='10' height='10'/>"
            "<line x1='0' y1='0' x2='10' y2='10'/></svg>"
        )
        cleaned, tags = normalise_svg(src)
        assert cleaned == ""
        assert any("no_text_label" in t for t in tags)


# ── Tier 5 — allow-list scrub ─────────────────────────────────────────────

class TestSecurityScrub:
    def test_script_tag_stripped(self):
        src = _well_formed("<script>alert(1)</script>")
        cleaned, tags = normalise_svg(src)
        assert cleaned
        assert "<script" not in cleaned.lower()
        assert any(t.startswith("stripped_tag:script") for t in tags)

    def test_foreign_object_stripped(self):
        src = _well_formed("<foreignObject><div>x</div></foreignObject>")
        cleaned, tags = normalise_svg(src)
        assert cleaned
        assert "foreignObject" not in cleaned
        # After stripping, base still has 2 primitives + text, so survives.

    def test_onload_attribute_stripped(self):
        src = (
            "<svg viewBox='0 0 100 100' xmlns='http://www.w3.org/2000/svg' "
            "onload='steal()'>"
            "<rect x='0' y='0' width='10' height='10'/>"
            "<line x1='0' y1='0' x2='10' y2='10'/>"
            "<text>hi</text></svg>"
        )
        cleaned, tags = normalise_svg(src)
        assert cleaned
        assert "onload" not in cleaned.lower()
        assert any("stripped_attr" in t and "onload" in t for t in tags)

    def test_javascript_href_stripped(self):
        src = _well_formed("<text href='javascript:alert(1)'>link</text>")
        cleaned, tags = normalise_svg(src)
        assert cleaned
        assert "javascript" not in cleaned.lower()
        assert any("stripped_external_ref" in t for t in tags)


# ── Unrecoverable inputs ──────────────────────────────────────────────────

class TestUnrecoverable:
    def test_empty_string(self):
        cleaned, tags = normalise_svg("")
        assert cleaned == ""
        assert "empty_source" in tags

    def test_gibberish(self):
        cleaned, tags = normalise_svg("not xml at all, no svg tag")
        assert cleaned == ""
        # Either parse-fail tag or no_svg_root — caller only cares
        # about the empty result.  Expect at least one failure tag.
        assert tags

    def test_non_svg_root(self):
        src = "<html><body>not svg</body></html>"
        cleaned, tags = normalise_svg(src)
        assert cleaned == ""


# ── Round-trip invariant ──────────────────────────────────────────────────

class TestRoundTrip:
    def test_normalised_output_reparses_strict(self):
        """Whatever the normaliser emits, strict ``ET.fromstring`` must
        accept it.  If this fails the frontend will tombstone."""
        for src in (
            _well_formed(),
            _well_formed("<text>A & B</text>"),
            _well_formed("<text>voltage < 240V</text>"),
            _well_formed("<text>a&nbsp;b&copy;c</text>"),
        ):
            cleaned, _ = normalise_svg(src)
            if cleaned:
                ET.fromstring(cleaned)  # must not raise

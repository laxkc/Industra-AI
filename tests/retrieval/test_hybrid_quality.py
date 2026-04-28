"""Phase D — chunk-type quality multiplier in RRF merge.

The hybrid retriever previously scored chunks purely by RRF rank.
That let polluted ``text`` chunks outrank clean ``steps`` / ``warning``
chunks on the same page when both matched the query.  Phase D adds a
small multiplier: structured chunks keep full weight, raw text gets a
mild penalty, and any text whose visible prefix contains known
pollution tokens gets a harder penalty.

Tests lock the ordering contract without re-testing the underlying
RRF math (covered elsewhere).
"""

from __future__ import annotations

from app.retrieval.hybrid import _chunk_quality_multiplier


def test_structured_chunks_full_weight():
    for t in ("steps", "table", "table_spec", "table_troubleshooting", "warning", "figure"):
        assert _chunk_quality_multiplier(chunk_type=t, text="any content") == 1.0


def test_raw_text_mild_penalty():
    mult = _chunk_quality_multiplier(chunk_type="text", text="clean prose about welding")
    assert 0.85 < mult < 1.0


def test_polluted_prefix_gets_hard_penalty():
    """A text chunk whose first 120 chars contain a known pollution
    token is penalised harder than a clean text chunk."""
    polluted = _chunk_quality_multiplier(
        chunk_type="text",
        text="yteFaS\nSlORtnOc\ne. Optional Settings: Press Main Control Knob.",
    )
    clean = _chunk_quality_multiplier(
        chunk_type="text",
        text="Set the welder for DCEP polarity when welding steel with flux-core.",
    )
    assert polluted < clean
    assert polluted <= 0.60  # combined text * pollution penalty


def test_footer_pollution_caught():
    """The repeating 'Item 57812 For technical questions' footer also
    triggers the pollution penalty."""
    mult = _chunk_quality_multiplier(
        chunk_type="text",
        text="Item 57812 For technical questions, please call 1-800-444-3353.",
    )
    assert mult <= 0.60


def test_unknown_chunk_type_defaults_to_full():
    """Defensive — unknown/new chunk types keep full weight so adding
    a new type doesn't silently demote retrieval quality."""
    assert _chunk_quality_multiplier(
        chunk_type="some_future_type",
        text="any content",
    ) == 1.0

"""Phase Z — extractor stack for task-specific diagrams.

Three layers (pattern / keyword / anchor), one combiner, one
confidence math.  Exposed surface is the base module; kind-specific
extractors (connection / setup / technique) live in their own files.
"""

from app.agents._extractors.base import (
    AGREEMENT_BONUS,
    ANCHOR_CONFIDENCE,
    CONFIDENCE_CAP,
    CombinedField,
    EvidenceAnchor,
    ExtractedField,
    GroundingRef,
    KEYWORD_CONFIDENCE,
    KeywordExtractor,
    PATTERN_CONFIDENCE,
    PatternExtractor,
    combine_extractions,
    overall_confidence,
)

__all__ = [
    "AGREEMENT_BONUS",
    "ANCHOR_CONFIDENCE",
    "CONFIDENCE_CAP",
    "CombinedField",
    "EvidenceAnchor",
    "ExtractedField",
    "GroundingRef",
    "KEYWORD_CONFIDENCE",
    "KeywordExtractor",
    "PATTERN_CONFIDENCE",
    "PatternExtractor",
    "combine_extractions",
    "overall_confidence",
]

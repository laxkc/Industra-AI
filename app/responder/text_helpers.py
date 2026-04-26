"""Pure text-shaping helpers used by the responder.

Schema-leak repair, escape-decode, section-name normalisation, refusal
detection, and the soft-accept gate that decides when a text response
satisfies an artifact intent.  No I/O, no Claude calls — every function
is a pure transform on its arguments.
"""
from __future__ import annotations

import re
from typing import Any


def _decode_escapes(text: str) -> str:
    """Decode literal escape sequences Claude sometimes emits inside
    ``answer_text`` when the model treats its own output as JSON.

    The model sometimes emits the two characters ``\\`` + ``n``
    between paragraphs instead of an actual newline; the frontend
    markdown renderer then prints them verbatim.  Targeted replacements
    only — not a generic ``unicode_escape`` decode (which would corrupt
    legitimate ``\\u00XX`` sequences).  Idempotent.
    """
    if not text or not isinstance(text, str):
        return text
    return (
        text
        .replace("\\n", "\n")
        .replace("\\t", "\t")
        .replace("\\r", "\r")
    )


# Schema field names that, when found in the form ``","fieldname":`` at the
# tail of ``answer_text``, indicate Claude wrote the rest of its tool_use
# payload INTO the answer text.  Matches the keys of ``_RESPONDER_TOOL`` /
# ``_DIAGRAM_RESPONDER_TOOL``.
_SCHEMA_LEAK_RE = re.compile(
    r'\s*\\?",\s*"(?:citations|artifact_type|artifact_payload|'
    r'confidence_band|safety_notes)"\s*:[\s\S]*$',
)


def _strip_schema_leak(text: str) -> tuple[str, bool]:
    """Detect + truncate the trailing schema-leak pattern Claude
    occasionally emits when it treats its own output as JSON.

    Pattern: ``...legitimate text","citations":[...],"artifact_type":...``
    The strip looks for the structural ``","fieldname":`` boundary
    where ``fieldname`` is one of the responder tool's own keys, and
    drops everything from there to end-of-string.

    Returns ``(cleaned_text, was_truncated)``.  Idempotent — running
    twice produces identical output.  Body text that legitimately
    contains words like ``"citations"`` won't false-positive because
    the regex requires the structural ``","key":`` prefix that prose
    never produces.
    """
    if not isinstance(text, str) or not text:
        return text, False
    cleaned = _SCHEMA_LEAK_RE.sub("", text)
    if cleaned == text:
        return text, False
    # Telemetry: emit one structured stdout line so log aggregation can
    # count drift without parsing turn_trace.
    print(
        '[prox:error] {"code":"answer_text_schema_leak",'
        f'"original_len":{len(text)},'
        f'"cleaned_len":{len(cleaned)},'
        '"source":"responder._strip_schema_leak"}'
    )
    return cleaned.rstrip(), True


# Section-heading sentinels that the ingestion chunker emits when the
# PDF page has no real heading.  These are placeholders — they should
# never reach the user as if they were legitimate section names.
_BLANK_SECTION_SENTINELS = frozenset({
    "untitled",
    "untitled section",
    "no section",
    "n/a",
    "",
})


def _normalise_section(section: str | None) -> str:
    """Replace ingestion-side placeholder section names with empty
    string so the frontend can render ``Page N`` cleanly instead of
    ``Page N · Untitled``.
    """
    if not section or not isinstance(section, str):
        return ""
    if section.strip().lower() in _BLANK_SECTION_SENTINELS:
        return ""
    return section.strip()


def _is_empty_content(canonical: Any) -> bool:
    """True when ``normalise_artifact`` produced a structurally empty
    result — an empty string for diagram/flowchart, an empty dict for
    calculator/configurator/card/table.  These would otherwise render
    as blank cards in the UI."""
    if canonical is None:
        return True
    if isinstance(canonical, str):
        return not canonical.strip()
    if isinstance(canonical, dict):
        return not canonical
    return False


# Narrow hard-refusal set — phrases that unambiguously mean "I cannot
# help at all."  When Claude emits ``artifact_type="text"`` for a
# non-text intent AND the text leads with one of these, we accept it
# as a valid low-confidence answer (the user sees Claude's refusal,
# not a generic template).
_HARD_REFUSAL_PATTERNS = (
    "i cannot help",
    "i can't help",
    "outside my scope",
    "beyond the scope",
    "i don't have access",
    "i do not have access",
    "i am unable to",
    "i'm unable to",
)

# Minimum length (chars) for soft-accept of text responses on artifact
# intents.  Below this, the response is too thin to be useful; falls
# through to the templated fallback.
_SOFT_ACCEPT_MIN_CHARS = 150


def _is_hard_refusal(answer_text: str) -> bool:
    """True when ``answer_text`` starts with an unambiguous refusal.
    Narrow list — kept grep-friendly and false-positive-resistant."""
    if not answer_text:
        return False
    head = answer_text[:400].lower()
    return any(pat in head for pat in _HARD_REFUSAL_PATTERNS)


def _soft_accept_text_for_artifact(
    answer_text: str,
    citations: list,
) -> bool:
    """Phase A gate — accept Claude's text response for an artifact
    intent when it looks like a genuine degraded answer rather than
    silence.  Signals:

      1. Length >= _SOFT_ACCEPT_MIN_CHARS (rejects trivial stubs).
      2. At least one citation (grounds the text in the manual).
      3. Not a hard refusal (those accept via a different path).

    When all three hold, the text is treated as a valid low-confidence
    answer; the templated fallback is skipped.  Observability: callers
    log ``"R-5 soft-accepted text for {intent} (len=, cites=)"`` so
    dashboards can track how often the contract relaxes."""
    if not answer_text or len(answer_text) < _SOFT_ACCEPT_MIN_CHARS:
        return False
    if not citations:
        return False
    if _is_hard_refusal(answer_text):
        return False
    return True


def _artifact_failure_reason(*, artifact_type: str, raw_artifact: Any) -> str:
    """Map the concrete "why didn't we get an artifact" case to a
    stable reason code for the error event.  Ops dashboards filter
    on this string; keep it narrow and grep-friendly.

    Ordering matters — an artifact_type=="text" downgrade is a more
    actionable signal than ``payload_missing`` so we report it first
    even when ``raw_artifact`` is also None.  Claude typically drops
    the payload AND flips the type together when it gives up on the
    diagram contract."""
    if artifact_type == "text":
        return "artifact_type_text_for_nontext_intent"
    if raw_artifact is None:
        return "payload_missing"
    if isinstance(raw_artifact, dict) and not raw_artifact:
        return "payload_empty_dict"
    if isinstance(raw_artifact, str) and not raw_artifact.strip():
        return "payload_empty_string"
    return "normalise_returned_empty"

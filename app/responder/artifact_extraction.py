"""Pull artifact source strings out of whatever shape Claude emitted."""
from __future__ import annotations

from typing import Any


def _extract_svg_from_payload(payload: Any) -> str:
    """Pull the SVG source string out of whatever shape Claude emitted.

    Claude sometimes returns ``artifact_payload`` as a plain string and
    sometimes as a dict wrapping the content under ``content`` / ``svg`` /
    ``source`` / ``xml``.  We return the raw string regardless of
    whether it looks like an SVG — the normaliser itself decides
    recoverability.  Returns ``""`` only when no string content is
    findable (e.g. payload is an empty dict)."""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        for key in ("content", "svg", "source", "xml"):
            v = payload.get(key)
            if isinstance(v, str) and v:
                return v
    return ""


def _extract_mermaid_from_payload(payload: Any) -> str:
    """Pull the Mermaid source string out of whatever shape Claude emitted.

    Same idea as ``_extract_svg_from_payload`` but the wrapper-key list
    differs: Mermaid drift tends to use ``content`` (per the skill prompt)
    or ``mermaid`` / ``source`` (when Claude ignores the instruction).
    The normaliser itself decides recoverability."""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        for key in ("content", "mermaid", "source"):
            v = payload.get(key)
            if isinstance(v, str) and v:
                return v
    return ""

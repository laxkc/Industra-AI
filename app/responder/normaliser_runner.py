"""SVG and Mermaid normaliser runners — repair Claude's emitted artifact
before it leaves the API, retrying once with a tag-aware hint when the
first pass is unrecoverable."""
from __future__ import annotations

import logging

from app import claude, config as _cfg
from app.mermaid_normaliser import normalise_mermaid
from app.svg_normaliser import normalise_svg

from .artifact_extraction import (
    _extract_mermaid_from_payload,
    _extract_svg_from_payload,
)
from .flowchart import _detect_flowchart_mode, _mermaid_retry_hint


logger = logging.getLogger(__name__)


def _cache_kwargs() -> dict:
    """Per-call cache markers — normaliser-hint retries reuse the same
    system + tool, so cache hits are guaranteed within the 5-min window."""
    return {
        "cache_system": _cfg.PROMPT_CACHE_ENABLED,
        "cache_tool":   _cfg.PROMPT_CACHE_ENABLED,
    }


def _user_as_text(user_message: str | list[dict]) -> str:
    """Collapse a multi-block user message back into a single string so
    the hint can be appended.  Hint retries are infrequent and benefit
    from system+tool caching but not from EVIDENCE caching (the user
    bytes differ from the primary call), so a string round-trip is fine."""
    if isinstance(user_message, str):
        return user_message
    return "\n\n".join(
        block.get("text", "")
        for block in user_message
        if isinstance(block, dict) and block.get("type") == "text"
    )


def _run_svg_normaliser(
    *,
    intent:          str,
    tool_input:      dict | None,
    system_prompt:   str,
    user_message:    str,
    responder_tool:  dict,
    skill_token_cap: int,
) -> tuple[dict | None, bool]:
    """Repair Claude-emitted SVG before it leaves the API.

    On unrecoverable input, retries once with an XML-escape hint.  Returns
    the (possibly-updated) ``tool_input`` and a flag the strict-artifact-
    contract guard reads to emit a precise reason.

    Skips entirely when the flag is off, the intent isn't ``diagram``, or
    Claude returned no usable dict."""
    if not (
        _cfg.SVG_NORMALISER_ENABLED
        and intent == "diagram"
        and isinstance(tool_input, dict)
    ):
        return tool_input, False

    raw_svg = _extract_svg_from_payload(tool_input.get("artifact_payload"))
    if not raw_svg:
        return tool_input, False

    cleaned, tags = normalise_svg(raw_svg)
    if cleaned:
        # Stuff the cleaned SVG back so ``normalise_artifact`` downstream
        # sees a well-formed document.
        tool_input["artifact_payload"] = {"content": cleaned}
        if tags:
            logger.info("svg_normaliser repaired diagram (tags=%s)", tags)
        return tool_input, False

    logger.warning(
        "svg_normaliser could not parse diagram (tags=%s) — retrying with "
        "XML-escape hint", tags,
    )
    hint_user = (
        _user_as_text(user_message)
        + "\n\nIMPORTANT: the previous SVG failed XML validation "
        "(reason: malformed markup).  Use ``&amp;`` instead of "
        "``&`` in text content, close every tag explicitly "
        "(e.g. ``<rect .../>``), and quote every attribute "
        "value with double quotes."
    )
    retry_tokens = min(max(skill_token_cap * 2, 4000), 8000)
    retry = claude.call_tool_use(
        system=system_prompt,
        user=hint_user,
        tool=responder_tool,
        max_tokens=retry_tokens,
        temperature=0.0,
        **_cache_kwargs(),
    )
    if not isinstance(retry, dict):
        return tool_input, True

    retry_svg = _extract_svg_from_payload(retry.get("artifact_payload"))
    if not retry_svg:
        return tool_input, True

    cleaned_retry, tags_retry = normalise_svg(retry_svg)
    if cleaned_retry:
        retry["artifact_payload"] = {"content": cleaned_retry}
        logger.info("svg_normaliser retry succeeded (tags=%s)", tags_retry)
        return retry, False

    logger.warning(
        "svg_normaliser retry still unrecoverable (tags=%s)", tags_retry,
    )
    return tool_input, True


def _run_mermaid_normaliser(
    *,
    intent:          str,
    tool_input:      dict | None,
    system_prompt:   str,
    user_message:    str,
    question:        str,
    responder_tool:  dict,
    skill_token_cap: int,
) -> tuple[dict | None, bool]:
    """Sister to ``_run_svg_normaliser`` — repairs Claude-emitted Mermaid
    before render.  On unrecoverable input, retries once with a tag-aware
    hint built from the normaliser's repair tags."""
    if not (
        _cfg.MERMAID_NORMALISER_ENABLED
        and intent == "flowchart"
        and isinstance(tool_input, dict)
    ):
        return tool_input, False

    raw_mermaid = _extract_mermaid_from_payload(tool_input.get("artifact_payload"))
    if not raw_mermaid:
        return tool_input, False

    mode = _detect_flowchart_mode(question)
    cleaned, tags = normalise_mermaid(raw_mermaid, mode=mode)
    if cleaned:
        tool_input["artifact_payload"] = {"content": cleaned}
        if tags:
            logger.info(
                "mermaid_normaliser repaired flowchart (mode=%s, tags=%s)",
                mode, tags,
            )
        return tool_input, False

    logger.warning(
        "mermaid_normaliser could not parse flowchart (mode=%s, tags=%s) — "
        "retrying with tag-aware hint", mode, tags,
    )
    hint_user = _user_as_text(user_message) + _mermaid_retry_hint(tags)
    retry_tokens = min(max(skill_token_cap * 2, 4000), 8000)
    retry = claude.call_tool_use(
        system=system_prompt,
        user=hint_user,
        tool=responder_tool,
        max_tokens=retry_tokens,
        temperature=0.0,
        **_cache_kwargs(),
    )
    if not isinstance(retry, dict):
        return tool_input, True

    retry_mermaid = _extract_mermaid_from_payload(retry.get("artifact_payload"))
    if not retry_mermaid:
        return tool_input, True

    cleaned_retry, tags_retry = normalise_mermaid(retry_mermaid, mode=mode)
    if cleaned_retry:
        retry["artifact_payload"] = {"content": cleaned_retry}
        logger.info(
            "mermaid_normaliser retry succeeded (mode=%s, tags=%s)",
            mode, tags_retry,
        )
        return retry, False

    logger.warning(
        "mermaid_normaliser retry still unrecoverable (tags=%s)", tags_retry,
    )
    return tool_input, True

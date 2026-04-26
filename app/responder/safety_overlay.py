"""Safety-callout extractor — scans retrieved chunks for safety-tagged
content and surfaces short notes the responder appends to its answer."""
from __future__ import annotations

from app import config as _cfg
from app.retrieval import RetrievalResult


# Section headings the manual uses for safety content.  Kept tiny
# + grep-friendly; broader matching happens via the keyword pass.
_SAFETY_SECTION_HINTS: tuple[str, ...] = (
    "safety", "hazard", "warning", "caution", "danger", "ppe",
)

# Hard-signal tokens in chunk text — case-insensitive.
_SAFETY_KEYWORDS: tuple[str, ...] = (
    "danger", "warning", "caution", "hazard", "shock", "arc flash",
    "fume", "ventilation", "ppe", "respirator", "burn",
    "explosion", "electrocut",
)

# Cap on overlay-extracted notes per turn — avoids drowning the UI
# in warnings when retrieval happens to surface the whole safety
# chapter.  The existing safety skill uses 3 as its soft cap.
_OVERLAY_MAX_NOTES: int = 3


def _overlay_safety(hits: list[RetrievalResult]) -> list[str]:
    """Return up to ``_OVERLAY_MAX_NOTES`` short safety callouts
    extracted from the retrieved chunks.  Pure text scan, no Claude
    call; runs in ~1 ms even on 10 chunks.

    Heuristic: a chunk qualifies when
      (a) its ``section_heading`` contains a safety hint token, OR
      (b) its ``text`` contains at least two safety-keyword tokens
          (one keyword is too noisy — any welding chunk mentions
          "burn" once).

    Each qualifying chunk contributes a single note — the first
    line of its text, trimmed to 200 chars.  The UI's warning card
    handles wrapping, so we keep the payload narrow.
    """
    notes: list[str] = []
    seen: set[str] = set()

    for h in hits or []:
        if len(notes) >= _OVERLAY_MAX_NOTES:
            break
        section = (h.section_heading or "").lower()
        text = (h.text or "")

        # (a) section-level match.
        section_hit = any(hint in section for hint in _SAFETY_SECTION_HINTS)

        # (b) keyword-density match: ≥ 2 safety keywords in the text.
        if not section_hit:
            text_lower = text.lower()
            hit_count = sum(1 for kw in _SAFETY_KEYWORDS if kw in text_lower)
            if hit_count < 2:
                continue

        # Build the note — first non-empty line, capped at 200 chars.
        for line in text.splitlines():
            line = line.strip()
            if not line or len(line) < 10:
                continue
            if len(line) > 200:
                line = line[:197].rstrip() + "…"
            key = line[:80]
            if key in seen:
                break
            seen.add(key)
            notes.append(line)
            break

    return notes


def _apply_safety_overlay(
    intent:        str,
    hits:          list[RetrievalResult],
    safety_notes:  list[str],
) -> list[str]:
    """Append overlay-extracted safety callouts to Claude's own
    ``safety_notes``.  Skipped unless flag is on AND intent is
    setup/troubleshooting.  Deduplicates by 80-char prefix so paraphrases
    of the same callout don't both surface."""
    if not (_cfg.SAFETY_OVERLAY_ENABLED and intent in ("setup", "troubleshooting")):
        return safety_notes

    extra = _overlay_safety(hits)
    if not extra:
        return safety_notes

    out = list(safety_notes)
    existing_prefixes = [s.strip()[:80] for s in out if isinstance(s, str)]
    for note in extra:
        note_prefix = note.strip()[:80]
        if any(
            note_prefix and (
                ep.startswith(note_prefix) or note_prefix.startswith(ep)
            )
            for ep in existing_prefixes
        ):
            continue
        out.append(note)
        existing_prefixes.append(note_prefix)
    return out

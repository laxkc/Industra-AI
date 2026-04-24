"""Page structuring via Claude vision.

Sends each page's raw text + available images to Claude and extracts a
structured JSON object consumed by the reconstruct phase.

Image strategy (multi-image):
  Image 0 — full-page screenshot  → spatial context, layout, text flow
  Image 1+ — large embedded crops → high-res detail, labels, specs

Output schema per page::

    {
      "page_number":        int,
      "section_title":      str | null,
      "is_new_section":     bool,
      "continues_previous": bool,
      "steps":              list[str],
      "figures":            list[{"figure_id": str, "description": str, "labels": list[str]}],
      "has_table":          bool,                # one-line fallback
      "table_description":  str | null,
      # Structured tables (preferred over the one-liner above):
      # - ``table_rows`` is the atomic retrieval unit for troubleshooting matrices
    #   (one row = one chunk). The chunker emits one ``table_troubleshooting``
    #   chunk per element.
    # - ``tables`` covers specs / settings tables (one chunk per whole table).
    #   Entries with ``table_type == "troubleshooting"`` are ignored by the
    #   chunker because those rows already come through ``table_rows``.
    "table_rows":         list[{
        "table_id":  str,
        "problem":   str,
        "causes":    list[str],
        "solutions": list[str]
    }],
    "tables":             list[{
        "table_id":   str,
        "table_type": "specs" | "settings" | "troubleshooting" | "other",
        "caption":    str | null,
        "headers":    list[str],
        "rows":       list[dict[str, str]],
        "notes":      str | null
    }],
    "warnings":           list[{
        "text":     str,   # verbatim — never paraphrased
        "severity": "note" | "caution" | "warning" | "danger"
    }],

    "page_type":          str,   # one of PAGE_TYPES
    "parse_failed":       bool,
    "model":              str
}
"""

import base64
import json
from pathlib import Path

import anthropic

from app import rate_limit
from app.config import ANTHROPIC_API_KEY, ANTHROPIC_MODEL, STORAGE_ROOT
from app.ingestion.page_schema import (  # re-exported for callers
    PAGE_TYPES,
    StructuredPage,
    failed_page as _failed_page_from_schema,
    validate_and_fill as _validate_and_fill_from_schema,
)

# ── Module-level client singleton ─────────────────────────────────────────────
# Re-using one Anthropic instance across all pages avoids creating a new HTTP
# connection pool for every page (was O(N) pool creations for an N-page doc).
# anthropic.Anthropic is thread-safe for concurrent messages.create calls.

_client: anthropic.Anthropic | None = None


def _get_client() -> anthropic.Anthropic:
    """Return the shared Anthropic client, creating it once on first call.

    ``max_retries=5`` lets the SDK handle 429s via the ``Retry-After``
    header with jittered exponential backoff. We do NOT wrap this with
    our own retry loop — that caused a 3×3 retry cascade against the
    ITPM bucket.
    """
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY, max_retries=5)
    return _client


# ── Constants ─────────────────────────────────────────────────────────────────
# Model id comes from `app.config` so deploys can pin a dated variant
# via the ``ANTHROPIC_MODEL`` env var without patching source.  Kept as
# a module-level alias so existing callers (`model=MODEL`) don't break.
MODEL = ANTHROPIC_MODEL

# PAGE_TYPES is imported from page_schema so tests can import it
# without anthropic.  Keeping the import in the module namespace for callers
# that already do ``from page_structurer import PAGE_TYPES``.
_ = PAGE_TYPES  # re-export preserved via import above; suppress unused warning.

SYSTEM_PROMPT = """\
You are a structured data extractor for technical product manuals.

Your job is to analyse a single page from a welding machine owner's manual and return a JSON object.

## Output rules
- Respond with ONLY the JSON object. No markdown fences. No explanation. No extra text.
- Every field listed below is required. Use null or [] for fields with no content.
- Never invent content that is not visible on the page.

## Image inputs

You may receive one or more images per page:

- The FIRST image is always a full-page screenshot at 96 DPI.
  Use it to understand the complete layout: heading positions, text flow,
  where diagrams sit relative to steps and captions.

- Any SUBSEQUENT images are high-resolution crops extracted directly from
  the PDF's embedded image objects.
  Use them to read fine detail: pin labels, wire gauges, part numbers,
  dimension tolerances, and small text inside diagrams that may be hard
  to read in the screenshot.

When completing the "figures" array, combine both sources:
- Use the screenshot to determine figure placement, surrounding context,
  and relationship to the steps on the page.
- Use the high-res crops to capture exact labels and values that are
  too small or low-resolution in the screenshot.

## JSON schema
{
  "page_number":        <integer — the page number provided in the input>,
  "section_title":      <string | null — the exact heading text that begins or continues on this page; null if no heading is visible>,
  "is_new_section":     <boolean — true ONLY if a new section heading STARTS on this page that was not present on the previous page>,
  "continues_previous": <boolean — true if the content clearly continues mid-sentence, mid-list, or mid-procedure from the previous page; always false for page 1>,
  "steps":              <array of strings — each numbered or lettered procedural step as a separate string, verbatim; empty array if no steps>,
  "figures":            <array of figure objects — see below; empty array if no diagrams or images>,
  "has_table":          <boolean — true if any data table is visible on this page>,
  "table_description":  <string | null — one sentence describing the table content; null if no table>,
  "tables":             <array of table objects — see below; empty array if no settings/specs tables>,
  "table_rows":         <array of troubleshooting-row objects — see below; empty array if no troubleshooting matrix>,
  "warnings":           <array of warning objects — see below; empty array if no safety callouts>,
  "page_type":          <string — one of: "cover", "toc", "safety", "specs", "procedural", "tips", "maintenance", "parts", "warranty", "other">
}

## Figure object schema
{
  "figure_id":   <string — format "fig_{page_number}_{index}" e.g. "fig_12_1">,
  "description": <string — 1-2 sentences describing what the diagram or image shows>,
  "labels":      <array of strings — every visible text label in the diagram>
}

## Table object schema  (use for SPECS / SETTINGS tables — NOT troubleshooting)
{
  "table_id":   <string — format "tbl_{page_number}_{index}" e.g. "tbl_12_1">,
  "table_type": <string — one of: "specs", "settings", "other">,
  "caption":    <string | null — the table caption or heading, verbatim; null if none>,
  "headers":    <array of strings — the column headers, verbatim, in visual order>,
  "rows":       <array of objects — one object per body row, keyed by the column header>,
  "notes":      <string | null — any asterisk / footnote text attached to the table; null if none>
}

## Troubleshooting row object schema  (use for TROUBLESHOOTING matrices)
{
  "table_id":   <string — shared across all rows of the same matrix>,
  "problem":    <string — the verbatim symptom / problem statement>,
  "causes":     <array of strings — each distinct cause as a separate item, verbatim>,
  "solutions":  <array of strings — each distinct fix / solution as a separate item, verbatim>
}

## Warning object schema
{
  "text":     <string — the FULL verbatim callout text, including the "WARNING:" / "DANGER:" / "CAUTION:" / "NOTE:" prefix. Never paraphrase. Never summarise.>,
  "severity": <string — one of: "note", "caution", "warning", "danger" — matching the printed label>
}

## Decision rules

section_title:
- Use the main section heading visible on this page.
- If the page is a continuation with no heading, use the heading from the section in progress (infer from content).
- Use null only if the page has no discernible section (e.g. blank, cover art only).

is_new_section:
- Set to true when a heading that introduces a new major topic appears on this page.
- Set to false if this page continues the same section as the previous page.

continues_previous:
- Set to true if the first line of body text is clearly a continuation (starts mid-sentence, mid-list, or continues a numbered sequence from the prior page).
- Set to false if the page starts fresh with a heading, introduction, or new topic.

steps:
- Extract every numbered (1. 2. 3.) or lettered (a. b. c.) procedural step as a separate array element.
- Include the step letter/number as part of the string e.g. "1. Connect electrode to negative terminal".
- Do NOT merge steps. Do NOT paraphrase.

figures:
- Include every diagram, schematic, photo, or labeled illustration visible in any of the images.
- Labels must include ALL text visible inside or directly adjacent to the diagram.
- Cross-reference the screenshot (context) and the high-res crops (detail) to capture complete label sets.

tables:
- Extract settings tables, specs tables, duty-cycle tables, polarity matrices — any grid of (input → value) data that isn't a troubleshooting matrix.
- Preserve units exactly as printed ("18.5 V", "320 ipm", "3/16 in").
- Row objects must use the column header strings (verbatim) as keys.
- If a cell is empty or a dash, omit the key from that row.

table_rows:
- Use ONLY for troubleshooting / fault-finding matrices that have columns like "Problem", "Cause", "Solution" (or "Symptom", "Possible Cause", "Remedy", etc).
- Emit one array element per body row of such a matrix.
- Split multi-cause cells on semicolons or bullet marks — each distinct cause is its own string.
- Split multi-step fix cells the same way — each distinct step/fix is its own string.
- If the same page has several troubleshooting matrices, share the ``table_id`` across rows of the same matrix and change it between matrices.

warnings:
- Capture every callout printed as "NOTE", "CAUTION", "WARNING", or "DANGER" — including ANSI-style safety colour banners.
- The ``text`` field must include the FULL body of the callout, verbatim, with the prefix label preserved. Do NOT drop the prefix.
- Set ``severity`` to match the printed label. If the label is ambiguous, default to "warning".
- Do not fabricate warnings for generic cautionary language that is not set off as a formal callout.

page_type:
- "cover"       — title page or product image page
- "toc"         — table of contents
- "safety"      — safety warnings and precautions
- "specs"       — specifications tables (duty cycle, wire sizes, electrical ratings)
- "procedural"  — setup or operating steps
- "tips"        — welding tips, technique guidance, weld diagnosis
- "maintenance" — maintenance, cleaning, storage
- "parts"       — parts list or parts diagram
- "warranty"    — warranty information
- "other"       — anything else
"""

# ── Image helpers ─────────────────────────────────────────────────────────────

def _gather_images(page_data: dict) -> list[Path]:
    """
    Return all image paths for this page as absolute filesystem paths.

    Order:
      [0] screenshot  — full-page context image (always first, always present
                        unless extraction_failed)
      [1+] crops      — large embedded image crops, in extraction order

    All paths are stored in the JSON as API-relative URLs
    (/assets/documents/{id}/images/...) and must be converted to absolute
    paths via STORAGE_ROOT before reading from disk.
    """
    def _to_abs(url: str) -> Path:
        return STORAGE_ROOT / url.lstrip("/assets/")

    paths: list[Path] = []

    # Screenshot first — spatial context for Claude
    if page_data.get("screenshot_path"):
        paths.append(_to_abs(page_data["screenshot_path"]))

    # Large crops next — high-res detail for labels and specs
    for url in page_data.get("image_paths") or []:
        paths.append(_to_abs(url))

    return paths


def _encode_image(image_path: Path) -> str | None:
    """Read an image file and return its base64 encoding. Returns None on failure."""
    try:
        return base64.standard_b64encode(image_path.read_bytes()).decode("utf-8")
    except Exception:
        return None


# ── Message builder ───────────────────────────────────────────────────────────

def _build_user_message(page_data: dict) -> list[dict]:
    """
    Construct the content blocks for the Claude user message.

    Block order (Claude attends to earlier blocks first):
      [0]   screenshot image block    — always included when available
      [1+]  large crop image blocks   — one per large embedded image
      [N]   text block                — page number + raw text + instruction

    This matches the ## Image inputs section in SYSTEM_PROMPT:
      first image  = screenshot  → use for context
      later images = crops       → use for detail
    """
    page_number = page_data["page_number"]
    raw_text = page_data.get("raw_text", "").strip()

    text_block = {
        "type": "text",
        "text": (
            f"Page number: {page_number}\n\n"
            f"Raw text extracted from this page:\n"
            f"---\n{raw_text}\n---\n\n"
            f"Extract the structured information from this page following the JSON schema exactly."
        ),
    }

    content: list[dict] = []

    # Add one image block per path — screenshot first, then large crops
    for image_path in _gather_images(page_data):
        if image_path.exists():
            encoded = _encode_image(image_path)
            if encoded:
                content.append({
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": encoded,
                    },
                })

    content.append(text_block)
    return content


# ── Response parser ───────────────────────────────────────────────────────────

def _parse_response(raw: str, page_number: int) -> dict | None:
    """
    Parse Claude's raw text response into a dict.
    Strips markdown fences if Claude added them despite instructions.
    Returns None if JSON parsing fails.
    """
    text = raw.strip()

    # Strip ```json ... ``` or ``` ... ``` fences
    if text.startswith("```"):
        lines = text.splitlines()
        # Remove first and last fence lines
        inner = lines[1:] if lines[0].startswith("```") else lines
        if inner and inner[-1].strip() == "```":
            inner = inner[:-1]
        text = "\n".join(inner).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _validate_and_fill(data: dict, page_number: int) -> StructuredPage:
    """Thin wrapper around :func:`page_schema.validate_and_fill` that
    injects this module's MODEL constant."""
    return _validate_and_fill_from_schema(data, page_number, model=MODEL)


# ── Main structuring function ─────────────────────────────────────────────────

def structure_page(page_data: dict) -> StructuredPage:
    """
    Send one page to Claude and return a StructuredPage.

    The SDK client is configured with ``max_retries=5`` and handles
    429 backoff via the ``Retry-After`` header itself — we do not wrap
    that with our own retry loop.  Hard failures (auth errors, network
    down, exhausted SDK retries) fall through to a ``_failed_page``.
    """
    client = _get_client()
    page_number = page_data["page_number"]
    user_content = _build_user_message(page_data)

    def _call(content: list[dict]) -> str:
        rate_limit.wait_if_paused()
        try:
            response = client.messages.create(
                model=MODEL,
                max_tokens=1024,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": content}],
            )
        except anthropic.RateLimitError as exc:
            # SDK already retried up to ``max_retries`` — if it still
            # raised, pause every other worker before they fire more
            # requests into an empty bucket.
            rate_limit.trip_from_exception(exc)
            raise
        return response.content[0].text

    try:
        raw = _call(user_content)
    except Exception:
        return _failed_page(page_number)

    parsed = _parse_response(raw, page_number)

    # ── Retry once with correction if JSON invalid ────────────────────────────
    if parsed is None:
        correction_content = user_content + [
            {
                "type": "text",
                "text": (
                    "Your previous response was not valid JSON. "
                    "Return ONLY the JSON object with no markdown fences and no extra text."
                ),
            }
        ]
        try:
            raw2 = _call(correction_content)
            parsed = _parse_response(raw2, page_number)
        except Exception:
            pass

    if parsed is None:
        return _failed_page(page_number)

    return _validate_and_fill(parsed, page_number)


def _failed_page(page_number: int) -> StructuredPage:
    """Thin wrapper around :func:`page_schema.failed_page`."""
    return _failed_page_from_schema(page_number, model=MODEL)


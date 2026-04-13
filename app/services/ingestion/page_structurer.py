"""
Phase 2 — Page Structuring via Claude.

Sends each page's raw text + best available image to Claude and extracts
a structured JSON object that Phase 3 (section reconstruction) uses.

Output schema per page:
{
    "page_number":        int,
    "section_title":      str | null,
    "is_new_section":     bool,
    "continues_previous": bool,
    "steps":              list[str],
    "figures":            list[{"figure_id": str, "description": str, "labels": list[str]}],
    "has_table":          bool,
    "table_description":  str | null,
    "page_type":          str,   # one of PAGE_TYPES
    "parse_failed":       bool,
    "model":              str
}
"""

import base64
import json
import time
from pathlib import Path
from dataclasses import dataclass, field

import anthropic

from app.config import ANTHROPIC_API_KEY

# ── Constants ─────────────────────────────────────────────────────────────────

MODEL = "claude-haiku-4-5"

PAGE_TYPES = {
    "cover", "toc", "safety", "specs",
    "procedural", "tips", "maintenance",
    "parts", "warranty", "other",
}

SYSTEM_PROMPT = """\
You are a structured data extractor for technical product manuals.

Your job is to analyse a single page from a welding machine owner's manual and return a JSON object.

## Output rules
- Respond with ONLY the JSON object. No markdown fences. No explanation. No extra text.
- Every field listed below is required. Use null or [] for fields with no content.
- Never invent content that is not visible on the page.

## JSON schema
{
  "page_number":        <integer — the page number provided in the input>,
  "section_title":      <string | null — the exact heading text that begins or continues on this page; null if no heading is visible>,
  "is_new_section":     <boolean — true ONLY if a new section heading STARTS on this page that was not present on the previous page>,
  "continues_previous": <boolean — true if the content clearly continues mid-sentence, mid-list, or mid-procedure from the previous page; always false for page 1>,
  "steps":              <array of strings — each numbered or lettered procedural step as a separate string, verbatim; empty array if no steps>,
  "figures":            <array of figure objects — see below; empty array if no diagrams or images>,
  "has_table":          <boolean — true if a data table is visible on this page>,
  "table_description":  <string | null — one sentence describing the table content; null if no table>,
  "page_type":          <string — one of: "cover", "toc", "safety", "specs", "procedural", "tips", "maintenance", "parts", "warranty", "other">
}

## Figure object schema
{
  "figure_id":   <string — format "fig_{page_number}_{index}" e.g. "fig_12_1">,
  "description": <string — 1-2 sentences describing what the diagram or image shows>,
  "labels":      <array of strings — every visible text label in the diagram>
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
- Include every diagram, schematic, photo, or labeled illustration.
- Labels must include ALL text visible inside or directly adjacent to the diagram.
- If the page image is a full-page screenshot and contains a diagram, describe what you see.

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

# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class FigureData:
    figure_id: str
    description: str
    labels: list[str] = field(default_factory=list)


@dataclass
class StructuredPage:
    page_number: int
    section_title: str | None
    is_new_section: bool
    continues_previous: bool
    steps: list[str]
    figures: list[FigureData]
    has_table: bool
    table_description: str | None
    page_type: str
    parse_failed: bool
    model: str

    def to_dict(self) -> dict:
        return {
            "page_number": self.page_number,
            "section_title": self.section_title,
            "is_new_section": self.is_new_section,
            "continues_previous": self.continues_previous,
            "steps": self.steps,
            "figures": [
                {
                    "figure_id": f.figure_id,
                    "description": f.description,
                    "labels": f.labels,
                }
                for f in self.figures
            ],
            "has_table": self.has_table,
            "table_description": self.table_description,
            "page_type": self.page_type,
            "parse_failed": self.parse_failed,
            "model": self.model,
        }


# ── Image helpers ─────────────────────────────────────────────────────────────

def _pick_image_path(page_data: dict) -> Path | None:
    """
    Select the best image to send to Claude for a given page.
    Priority: screenshot (full page context) > first embedded image > None.
    Screenshots give Claude the complete visual layout including text positioning.
    Embedded images are used only when no screenshot is available.
    """
    from app.config import STORAGE_ROOT

    if page_data.get("screenshot_path"):
        # screenshot_path is stored as /assets/documents/{id}/images/...
        # Convert to absolute filesystem path
        asset_rel = page_data["screenshot_path"].lstrip("/assets/")
        return STORAGE_ROOT / asset_rel

    if page_data.get("image_paths"):
        asset_rel = page_data["image_paths"][0].lstrip("/assets/")
        return STORAGE_ROOT / asset_rel

    return None


def _encode_image(image_path: Path) -> str | None:
    """Read an image file and return its base64 encoding. Returns None on failure."""
    try:
        return base64.standard_b64encode(image_path.read_bytes()).decode("utf-8")
    except Exception:
        return None


# ── Message builder ───────────────────────────────────────────────────────────

def _build_user_message(page_data: dict) -> list[dict]:
    """
    Construct the content blocks for the user message.
    Always includes a text block. Adds an image block if available.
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

    # Image block first — Claude attends to images before text
    image_path = _pick_image_path(page_data)
    if image_path and image_path.exists():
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
    """
    Validate parsed dict against expected schema.
    Fill missing fields with safe defaults — never raise.
    """
    figures = []
    for i, fig in enumerate(data.get("figures") or [], start=1):
        if not isinstance(fig, dict):
            continue
        figures.append(FigureData(
            figure_id=fig.get("figure_id") or f"fig_{page_number}_{i}",
            description=fig.get("description") or "",
            labels=[str(l) for l in (fig.get("labels") or [])],
        ))

    page_type = data.get("page_type") or "other"
    if page_type not in PAGE_TYPES:
        page_type = "other"

    return StructuredPage(
        page_number=data.get("page_number") or page_number,
        section_title=data.get("section_title") or None,
        is_new_section=bool(data.get("is_new_section", False)),
        continues_previous=bool(data.get("continues_previous", False)),
        steps=[str(s) for s in (data.get("steps") or [])],
        figures=figures,
        has_table=bool(data.get("has_table", False)),
        table_description=data.get("table_description") or None,
        page_type=page_type,
        parse_failed=False,
        model=MODEL,
    )


# ── Main structuring function ─────────────────────────────────────────────────

def structure_page(page_data: dict) -> StructuredPage:
    """
    Send one page to Claude and return a StructuredPage.

    Retry strategy:
    - Invalid JSON → retry once with an explicit correction prompt
    - Rate limit (429) → exponential backoff up to 3 retries
    - Any other API error → retry once after 3s
    - Exhausted retries → return parse_failed=True with safe defaults
    """
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    page_number = page_data["page_number"]
    user_content = _build_user_message(page_data)

    def _call(content: list[dict]) -> str:
        response = client.messages.create(
            model=MODEL,
            max_tokens=1024,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": content}],
        )
        return response.content[0].text

    # ── Attempt 1 ────────────────────────────────────────────────────────────
    raw = None
    for attempt in range(3):
        try:
            raw = _call(user_content)
            break
        except anthropic.RateLimitError:
            wait = 2 ** (attempt + 1)  # 2s, 4s, 8s
            time.sleep(wait)
        except anthropic.APIStatusError:
            if attempt < 2:
                time.sleep(3)
            else:
                break
        except Exception:
            break

    if raw is None:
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
    """Safe fallback for a page that could not be structured."""
    return StructuredPage(
        page_number=page_number,
        section_title=None,
        is_new_section=False,
        continues_previous=False,
        steps=[],
        figures=[],
        has_table=False,
        table_description=None,
        page_type="other",
        parse_failed=True,
        model=MODEL,
    )


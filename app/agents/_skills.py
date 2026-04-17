"""
Skill loader for :mod:`app.agents.responder`.

A skill is a markdown file under ``app/skills/`` with YAML frontmatter:

    ---
    version: 1
    last_updated: 2026-04-17
    intent: troubleshooting
    preferred_output: flowchart
    token_cap: 500
    ---
    # Troubleshooting Skill
    ...

Frontmatter is parsed with a tiny hand-rolled parser (no PyYAML dep so
tests stay lightweight).  The body (markdown below the frontmatter) is
kept verbatim and concatenated with ``_house_style.md`` before being
passed to the Responder's system prompt.

Skills are loaded once per process and cached in-memory.  Tests can
call :func:`reload_skills` after editing a markdown file to re-read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

# ── Paths ────────────────────────────────────────────────────────────────────

_SKILLS_DIR = Path(__file__).resolve().parents[1] / "skills"
_HOUSE_STYLE_FILE = _SKILLS_DIR / "_house_style.md"


# ── Dataclass ───────────────────────────────────────────────────────────────

@dataclass
class Skill:
    filename: str                 # e.g. "troubleshooting.md"
    intent: str                   # "troubleshooting" | "setup" | ...
    preferred_output: str         # "flowchart" | "text" | ...
    token_cap: int                # per-skill max_tokens for the Responder
    version: int
    body_markdown: str            # the instructions — no frontmatter


# ── Frontmatter parser (tiny, dep-free) ─────────────────────────────────────

_FRONT_RE = re.compile(r"\A---\s*\n(?P<front>.*?)\n---\s*\n(?P<body>.*)\Z", re.S)


def _parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    """Return (frontmatter_dict, body).  Falls back to ({}, raw) if no fence."""
    m = _FRONT_RE.match(raw)
    if not m:
        return {}, raw
    front: dict[str, str] = {}
    for line in m.group("front").splitlines():
        if not line.strip() or line.strip().startswith("#"):
            continue
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        front[k.strip()] = v.strip().strip('"').strip("'")
    return front, m.group("body").lstrip("\n")


def _as_int(raw: str | None, default: int) -> int:
    try:
        return int(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default


# ── Loader ──────────────────────────────────────────────────────────────────

def _load_file(path: Path) -> Skill:
    raw = path.read_text(encoding="utf-8")
    front, body = _parse_frontmatter(raw)
    return Skill(
        filename=path.name,
        intent=front.get("intent", path.stem),
        preferred_output=front.get("preferred_output", "text"),
        token_cap=_as_int(front.get("token_cap"), 600),
        version=_as_int(front.get("version"), 1),
        body_markdown=body,
    )


@lru_cache(maxsize=1)
def _house_style() -> str:
    """Return the body of _house_style.md (or empty string if missing)."""
    if not _HOUSE_STYLE_FILE.exists():
        return ""
    _, body = _parse_frontmatter(_HOUSE_STYLE_FILE.read_text(encoding="utf-8"))
    return body


@lru_cache(maxsize=1)
def _all_skills() -> dict[str, Skill]:
    """Map filename → Skill for every *.md under app/skills/ except _house_style.md."""
    out: dict[str, Skill] = {}
    if not _SKILLS_DIR.is_dir():
        return out
    for p in sorted(_SKILLS_DIR.glob("*.md")):
        if p.name.startswith("_"):
            continue
        try:
            out[p.name] = _load_file(p)
        except Exception:  # pragma: no cover — defensive
            continue
    return out


def reload_skills() -> None:
    """Invalidate the in-memory cache — call after editing a skill file in tests."""
    _all_skills.cache_clear()
    _house_style.cache_clear()


# ── Public API ──────────────────────────────────────────────────────────────

def list_skills() -> list[Skill]:
    """All loaded skills, sorted by filename."""
    return list(_all_skills().values())


def get_skill(filename: str) -> Skill | None:
    """Fetch a skill by filename; returns None if not found."""
    return _all_skills().get(filename)


def skill_for_intent(intent: str) -> Skill | None:
    """Find the first skill whose frontmatter intent matches ``intent``."""
    for s in _all_skills().values():
        if s.intent == intent:
            return s
    return None


def default_skill() -> Skill:
    """The general fallback skill.  Raises if missing — that's a bug."""
    s = _all_skills().get("general.md")
    if s is None:
        raise RuntimeError("app/skills/general.md is missing — required as fallback skill.")
    return s


def render_system_prompt(skill: Skill) -> str:
    """
    Concatenate the house style + skill body into the system prompt the
    Responder sends to Claude.  House style first, skill body last so
    skill-specific rules can override.
    """
    house = _house_style()
    parts: list[str] = []
    if house:
        parts.append(house.rstrip())
        parts.append("")
        parts.append("---")
        parts.append("")
    parts.append(skill.body_markdown.rstrip())
    return "\n".join(parts)

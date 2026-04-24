"""Skill loader.

A skill is a markdown file under ``app/skills/`` with YAML frontmatter:

    ---
    name: generate-answer
    description: Answer user questions using retrieved context.
    ---
    # Skill body
    ...

Frontmatter is parsed with a tiny hand-rolled parser (no PyYAML dep).
Skills are loaded once per process and cached. :func:`reload_skills`
clears the cache (for tests that edit files at runtime).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

_SKILLS_DIR = Path(__file__).resolve().parent / "skills"


@dataclass
class Skill:
    filename: str
    name: str
    description: str
    token_cap: int
    body_markdown: str


_FRONT_RE = re.compile(r"\A---\s*\n(?P<front>.*?)\n---\s*\n(?P<body>.*)\Z", re.S)


def _parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    m = _FRONT_RE.match(raw)
    if not m:
        return {}, raw
    front: dict[str, str] = {}
    for line in m.group("front").splitlines():
        if not line.strip() or line.strip().startswith("#") or ":" not in line:
            continue
        k, _, v = line.partition(":")
        front[k.strip()] = v.strip().strip('"').strip("'")
    return front, m.group("body").lstrip("\n")


def _as_int(raw: str | None, default: int) -> int:
    try:
        return int(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default


def _load_file(path: Path) -> Skill:
    raw = path.read_text(encoding="utf-8")
    front, body = _parse_frontmatter(raw)
    return Skill(
        filename=path.name,
        name=front.get("name", path.stem),
        description=front.get("description", ""),
        token_cap=_as_int(front.get("token_cap"), 600),
        body_markdown=body,
    )


@lru_cache(maxsize=1)
def _all_skills() -> dict[str, Skill]:
    out: dict[str, Skill] = {}
    if not _SKILLS_DIR.is_dir():
        return out
    for p in sorted(_SKILLS_DIR.glob("*.md")):
        if p.name.startswith("_"):
            continue
        try:
            out[p.name] = _load_file(p)
        except Exception:  # pragma: no cover
            continue
    return out


def reload_skills() -> None:
    _all_skills.cache_clear()


def list_skills() -> list[Skill]:
    return list(_all_skills().values())


def get_skill(filename: str) -> Skill | None:
    return _all_skills().get(filename)


def default_skill() -> Skill:
    s = _all_skills().get("generate_answer.md")
    if s is None:
        raise RuntimeError("app/skills/generate_answer.md is missing — required as fallback skill.")
    return s


def render_system_prompt(skill: Skill) -> str:
    return skill.body_markdown.rstrip()


# ── Startup skill-registry check ────────────────────────────────────────────
# Fails startup if any skill the responder might look up is missing or
# unparseable.  Eliminates the silent fallback to ``default_skill()``
# where a missing markdown file downgrades one intent's pipeline
# without anyone noticing.

# Meta skills — called outside the intent dispatch table but still
# required for the responder to function.  ``plan_diagram.md`` is
# flag-gated but still required on disk: a missing file with the flag
# flipped is a worse failure mode than a missing file with flag off.
REQUIRED_META_SKILLS: tuple[str, ...] = (
    "detect_intent.md",
    "clarify_request.md",
    "suggest_next.md",
    "plan_diagram.md",
    # ``retrieve_context.md`` — documentation-only, not Claude-facing.
    # Excluded here; re-add if a skill call starts invoking it.
)


class SkillRegistryError(RuntimeError):
    """Raised at startup when the skill-registry integrity check fails.

    Carries ``missing`` (files not found / unparseable) so the error
    message lists every offender at once instead of one-at-a-time."""

    def __init__(self, missing: list[str]) -> None:
        self.missing = list(missing)
        names = ", ".join(missing)
        super().__init__(
            f"skill registry check failed — missing or unparseable: {names}"
        )


def verify_skill_registry(intent_to_skill: dict[str, str] | None = None) -> list[str]:
    """Assert every skill file the responder might invoke is present
    and parses.  Returns the list of missing filenames (empty iff
    everything is present).

    The expected roster is ``intent_to_skill.values()`` ∪
    ``REQUIRED_META_SKILLS``.  When ``intent_to_skill`` is None we
    import the responder's dict at call time — avoids a hard import
    at module load so this module stays dependency-light.
    """
    if intent_to_skill is None:
        from app.responder import _INTENT_TO_SKILL  # noqa: PLC0415
        intent_to_skill = _INTENT_TO_SKILL

    expected: set[str] = set(intent_to_skill.values()) | set(REQUIRED_META_SKILLS)
    # Clear the cache so tests that delete / restore files see a fresh view.
    _all_skills.cache_clear()
    have = set(_all_skills().keys())
    missing = sorted(expected - have)
    return missing


def assert_skill_registry(intent_to_skill: dict[str, str] | None = None) -> None:
    """Startup-time helper: wraps :func:`verify_skill_registry` and
    raises :class:`SkillRegistryError` when anything is missing."""
    missing = verify_skill_registry(intent_to_skill)
    if missing:
        raise SkillRegistryError(missing)


__all__ = [
    "REQUIRED_META_SKILLS",
    "Skill",
    "SkillRegistryError",
    "assert_skill_registry",
    "default_skill",
    "get_skill",
    "list_skills",
    "reload_skills",
    "render_system_prompt",
    "verify_skill_registry",
]

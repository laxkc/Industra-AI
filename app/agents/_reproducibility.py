"""
Reproducibility collector (§10.6 of the refactor plan).

Every turn the Orchestrator runs, we snapshot the *versions* of every
prompt file, skill file, and data file that could change an answer.
These snapshots ride along on :class:`TurnResult` and are persisted to
``session_queries.prompt_versions_json`` / ``data_versions_json`` so a
past turn can be replayed against the exact bytes that produced it.

Why it matters
--------------
Prompt drift is one of the named Phase-5 failure modes.  Without a
version snapshot you can't distinguish "retrieval regressed" from
"someone edited ``safety.md`` on Tuesday".  With one, a failure report
pins down which set of files was in use — weekly triage can then ask
"did this hallucination happen after the ``duty_cycle.md`` v2 change?"
and answer decisively.

What counts as a version
------------------------
* Each skill markdown file carries a ``version:`` line in its
  frontmatter; :mod:`app.agents._skills` already parses it.
* Each ``data/*.json`` file has ``_meta.version``; :mod:`app.tools._data_store`
  exposes :func:`version_of`.
* System prompts for the Planner / Responder / Verifier are kept in
  code; we hash their source bytes to produce a synthetic version.

The collector is fast (no I/O the first call after the skill loader
caches), cheap to call on every turn, and never raises.
"""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover — import-cycle shim
    from app.agents._memory import MemorySnapshot

logger = logging.getLogger(__name__)


# ── Prompt version helpers ──────────────────────────────────────────────────

def _source_hash(obj: Any, length: int = 8) -> str:
    """Produce a short, deterministic hash of a string's bytes."""
    try:
        import inspect
        src = inspect.getsource(obj) if callable(obj) else str(obj)
    except (TypeError, OSError):
        src = repr(obj)
    return hashlib.sha256(src.encode("utf-8", "replace")).hexdigest()[:length]


def prompt_versions() -> dict[str, str]:
    """Return a dict of prompt identifier → short hash.

    Entries include:
      * Every loaded skill (``skill:<filename>`` → frontmatter version)
      * ``house_style`` → hash of the house-style markdown body
      * ``planner`` → hash of the Planner's source module
      * ``responder_tool_schema`` → hash of the Responder's tool_use schema
      * ``verifier`` → hash of the Verifier's grounding + safety functions

    The identifiers are stable across phases so persisted rows stay
    comparable after a deploy.
    """
    out: dict[str, str] = {}

    # Skills (frontmatter version field)
    try:
        from app.agents import _skills
        for s in _skills.list_skills():
            out[f"skill:{s.filename}"] = str(s.version)
        out["house_style"] = _source_hash(_skills._house_style())
    except Exception:  # pragma: no cover
        logger.exception("failed to collect skill versions")

    # Code-level prompts — use source hashes.
    try:
        from app.agents import planner as _pl
        from app.agents import responder as _rp
        from app.agents import verifier_agent as _va
        out["planner"]              = _source_hash(_pl.plan_query)
        out["responder_tool_schema"] = _source_hash(_rp.RESPONDER_TOOL)
        out["responder"]            = _source_hash(_rp.respond)
        out["verifier"]             = _source_hash(_va.verify)
    except Exception:  # pragma: no cover
        logger.exception("failed to collect code-level prompt versions")

    return out


# ── Data version helpers ────────────────────────────────────────────────────

def data_versions() -> dict[str, int]:
    """Return ``{filename: _meta.version}`` for every file under ``data/``."""
    out: dict[str, int] = {}
    try:
        from app.tools._data_store import FILES, version_of
        for name in FILES:
            try:
                out[f"data:{name}.json"] = int(version_of(name))
            except Exception:
                out[f"data:{name}.json"] = -1
    except Exception:  # pragma: no cover
        logger.exception("failed to collect data versions")
    return out


# ── Memory version helpers (Phase Y-12) ─────────────────────────────────────

def memory_versions_read(snap: "MemorySnapshot | None") -> dict[str, int]:
    """Extract ``{namespace: version}`` from a memory snapshot.

    A deterministic replay needs to know which *versions* of each
    namespace the planner / reasoner saw — not just which namespaces
    were loaded.  A later write bumps the version; without this map the
    replay would silently see the newer content.
    """
    if snap is None or not snap.namespaces:
        return {}
    return {name: int(entry.version) for name, entry in snap.namespaces.items()}


# ── Public collector ────────────────────────────────────────────────────────

def snapshot(memory: "MemorySnapshot | None" = None) -> dict[str, Any]:
    """Compact reproducibility dict attached to every :class:`TurnResult`.

    Shape::

        {
            "prompts":   {"skill:safety.md": "1", "planner": "a1b2c3d4", ...},
            "data":      {"data:synonyms.json": 1, ...},
            "memory":    {"versions_read": {"session_state": 3, ...}},
            "schema_version": 1,
        }

    ``memory`` is the snapshot the orchestrator loaded in Step 0 — its
    namespace versions are pinned so frozen-mode replays resolve reads
    to the exact row-versions the live turn saw.  Omitted (empty map)
    when memory is off or the session had no namespaces.
    """
    return {
        "prompts":        prompt_versions(),
        "data":           data_versions(),
        "memory":         {"versions_read": memory_versions_read(memory)},
        "schema_version": 1,
    }

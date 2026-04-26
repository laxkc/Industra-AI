"""R-9 — startup skill-registry check.

Fails startup when any file in ``_INTENT_TO_SKILL.values()`` ∪
``REQUIRED_META_SKILLS`` is missing from disk or unparseable.
Eliminates the silent ``default_skill()`` fallback that lets an
accidentally-deleted skill downgrade a whole intent's pipeline.

Tests here:
  * the real repository passes the check (sanity);
  * a missing dispatch-table skill is caught;
  * a missing meta skill is caught;
  * ``assert_skill_registry`` raises a readable error listing
    every offender, not just the first;
  * the expected roster matches what the responder actually
    imports (drift guard).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app import skills
from app.skills import (
    REQUIRED_META_SKILLS,
    SkillRegistryError,
    assert_skill_registry,
    verify_skill_registry,
)


@pytest.fixture(autouse=True)
def _reset_skills_cache():
    """Every test in this file either monkeypatches ``_SKILLS_DIR`` or
    calls ``verify_skill_registry`` (which clears the cache on entry).
    An autouse teardown clears the cache AFTER each test too so
    downstream tests that call ``skills.default_skill()`` don't see a
    stale tmp-path view.  Without this, running the full suite after
    these registry tests fails with "generate_answer.md is missing"."""
    yield
    skills._all_skills.cache_clear()


# ── Real repo ──────────────────────────────────────────────────────────────

def test_real_repository_passes_registry_check():
    """The as-shipped repository must pass this check.  If it
    doesn't, someone deleted a skill without updating the map."""
    missing = verify_skill_registry()
    assert missing == [], f"real skill registry has missing files: {missing}"


# ── Dispatch-table miss ────────────────────────────────────────────────────

def test_missing_dispatch_skill_is_flagged():
    """Simulate ``_INTENT_TO_SKILL`` pointing at a file that
    doesn't exist on disk.  The checker returns that filename."""
    fake_map = {
        "setup":    "generate_steps.md",     # exists
        "question": "nonexistent_skill.md",  # doesn't exist
    }
    missing = verify_skill_registry(fake_map)
    # Non-existent dispatch entry appears in the missing list;
    # existing meta skills are still required.
    assert "nonexistent_skill.md" in missing


def test_assert_raises_skillregistry_error_listing_missing():
    fake_map = {
        "setup":    "missing_a.md",
        "question": "missing_b.md",
    }
    with pytest.raises(SkillRegistryError) as excinfo:
        assert_skill_registry(fake_map)
    err = excinfo.value
    # Both missing entries surface on the exception, not just one.
    assert "missing_a.md" in err.missing
    assert "missing_b.md" in err.missing
    msg = str(err)
    assert "missing_a.md" in msg
    assert "missing_b.md" in msg


# ── Meta-skill miss (file deleted, restored after) ────────────────────────

def test_missing_meta_skill_is_flagged(tmp_path, monkeypatch):
    """Redirect the skills directory to a tmp path that is
    missing one of the meta skills, then check."""
    # Build a tmp skills dir containing only dispatch-table skills.
    # Meta skills (detect_intent.md, suggest_next.md, clarify_request.md)
    # are deliberately omitted so the checker flags them.
    from app.responder import _INTENT_TO_SKILL

    tmp_dir = tmp_path / "skills"
    tmp_dir.mkdir()
    for fname in set(_INTENT_TO_SKILL.values()):
        (tmp_dir / fname).write_text("---\nname: x\n---\nbody\n")

    monkeypatch.setattr(skills, "_SKILLS_DIR", tmp_dir)
    missing = verify_skill_registry(_INTENT_TO_SKILL)
    # Every meta skill is missing from this tmp dir.
    for meta in REQUIRED_META_SKILLS:
        assert meta in missing


# ── Drift guard: meta list stays aligned with what responder uses ─────────

def test_meta_skills_match_responder_calls():
    """A grep-style drift guard: every skill filename passed to
    ``skills.get_skill(...)`` inside responder.py that isn't in
    ``_INTENT_TO_SKILL`` MUST be listed in ``REQUIRED_META_SKILLS``.
    Otherwise a missing meta skill could slip past the startup
    assertion."""
    import re
    responder_pkg = Path(__file__).resolve().parents[1] / "app" / "responder"
    responder_src = "\n".join(p.read_text() for p in sorted(responder_pkg.glob("*.py")))

    # Match literal ``"skill_name.md"`` string arguments to get_skill.
    called = set(re.findall(
        r'get_skill\(\s*"([^"]+\.md)"\s*\)', responder_src,
    ))
    from app.responder import _INTENT_TO_SKILL

    # Each called-by-literal skill should be either in the dispatch
    # map or in the required-meta list.
    expected = set(_INTENT_TO_SKILL.values()) | set(REQUIRED_META_SKILLS)
    orphans = called - expected
    assert not orphans, (
        f"responder.py hardcodes get_skill() for {sorted(orphans)!r} "
        "but they're not in _INTENT_TO_SKILL or REQUIRED_META_SKILLS — "
        "add them to REQUIRED_META_SKILLS so R-9 can fail startup when "
        "they go missing."
    )


# ── Expected meta roster ──────────────────────────────────────────────────

def test_required_meta_skills_roster_is_stable():
    """Pin the meta roster so a quiet removal fires a visible test
    failure and the plan owner has to confirm the change."""
    assert set(REQUIRED_META_SKILLS) == {
        "detect_intent.md",
        "clarify_request.md",
        "suggest_next.md",
        "plan_diagram.md",   # R-10 — flag-gated but always required on disk
    }


# ── Cache-clear semantics ─────────────────────────────────────────────────

def test_verify_clears_cache_so_filesystem_changes_are_seen(tmp_path, monkeypatch):
    """``verify_skill_registry`` calls ``cache_clear`` before
    reading the filesystem, so a file that gets created between
    two calls is picked up on the second call."""
    tmp_dir = tmp_path / "skills"
    tmp_dir.mkdir()
    monkeypatch.setattr(skills, "_SKILLS_DIR", tmp_dir)

    fake_map = {"question": "only_one.md"}
    # First call: file absent → missing.
    assert "only_one.md" in verify_skill_registry(fake_map)
    # Create the file + try again → no longer missing.
    (tmp_dir / "only_one.md").write_text("---\nname: only\n---\nbody\n")
    # Also seed meta skills so only our target needs to be tested.
    for meta in REQUIRED_META_SKILLS:
        (tmp_dir / meta).write_text("---\nname: m\n---\nbody\n")
    missing = verify_skill_registry(fake_map)
    assert missing == []


# ── Phase B — artifact skills must carry the degrade-to-text clause ──

def test_artifact_skills_have_degrade_to_text_clause():
    """Every artifact skill prompt must tell Claude how to fall back to
    a grounded text answer when the artifact can't be produced.
    Without this clause the model either refuses outright or produces
    a malformed artifact that R-5 rejects.  Phase B guarantees the
    clause exists in all four artifact skills."""
    skill_dir = Path(__file__).parent.parent / "app" / "skills"
    artifact_skills = [
        "generate_configurator.md",
        "generate_calculator.md",
        "generate_diagram.md",
        "generate_flowchart.md",
    ]
    for fname in artifact_skills:
        body = (skill_dir / fname).read_text()
        # The heading text we insert in each skill.
        assert "When the evidence can't support" in body, (
            f"{fname}: missing Phase B 'When the evidence can't support' section"
        )
        # Each clause must tell Claude to set artifact_type to text.
        assert 'artifact_type: "text"' in body, (
            f"{fname}: degrade clause must instruct artifact_type=text"
        )
        # Each clause must require citations on the degraded answer.
        assert "citations" in body.lower(), (
            f"{fname}: degrade clause must require citations"
        )

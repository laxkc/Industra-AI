"""Shared fixtures for eval-layer tests.

Phase Z flags default to False here too, so eval / routing tests
that assume pre-Z behaviour stay environment-independent.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _z_flags_off_by_default(monkeypatch):
    """Force every Phase Z feature flag to False before each test.
    Pre-Z routing tests (onboarding cluster, etc.) fail when the
    ambient ``.env`` enables Z skills — they expect the old rule
    priorities.  Tests that need a Z flag on flip it explicitly."""
    import app.config as cfg
    for flag in (
        "DIAGRAM_CONNECTION_ENABLED",
        "DIAGRAM_SETUP_STEPS_ENABLED",
        "DIAGRAM_TECHNIQUE_ENABLED",
        "DIAGRAM_SPEC_VALIDATION_ENABLED",
        "DIAGRAM_SEMANTIC_VERIFIER_ENABLED",
        "DIAGRAM_TARGETED_RETRY_ENABLED",
    ):
        if hasattr(cfg, flag):
            monkeypatch.setattr(cfg, flag, False)
    yield

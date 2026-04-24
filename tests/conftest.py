"""
Top-level pytest fixtures for the Prox backend.

Most tests should not need Postgres, Weaviate, or the Anthropic API.  The
``integration`` marker is reserved for tests that require those services.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _force_intent_v1_by_default(monkeypatch):
    """Most tests predate R-1's ``INTENT_V2_ENABLED`` flag and script
    Claude responses in the v1 ``{"intent": "..."}`` shape.  When
    the ``.env`` flips the flag ON for live use, those tests start
    failing because the responder expects the v2 ranked-list shape.

    Force v1 by default; ``test_intent_v2.py`` and anyone else testing
    the v2 path opts in explicitly via its own ``monkeypatch.setattr``."""
    from app import config as _cfg
    monkeypatch.setattr(_cfg, "INTENT_V2_ENABLED", False, raising=False)


@pytest.fixture(autouse=True)
def _force_svg_normaliser_off_by_default(monkeypatch):
    """The SVG normaliser runs post-responder and can force a second
    Claude call (the XML-escape-hint retry) when the scripted diagram
    payload doesn't pass the structural gate.  Most tests use minimal
    placeholder SVGs that wouldn't — so we default the flag OFF and
    let ``test_svg_normaliser_integration.py`` opt in explicitly."""
    from app import config as _cfg
    monkeypatch.setattr(_cfg, "SVG_NORMALISER_ENABLED", False, raising=False)


@pytest.fixture(autouse=True)
def _force_mermaid_normaliser_off_by_default(monkeypatch):
    """Mirror of the SVG-normaliser fixture for Mermaid.  Most flowchart
    tests script minimal Mermaid bodies that wouldn't pass the
    structural gate (no edges, etc.); leaving the flag ON would force
    a retry-with-hint and double the Claude calls per test.  The
    integration suite opts in explicitly."""
    from app import config as _cfg
    monkeypatch.setattr(_cfg, "MERMAID_NORMALISER_ENABLED", False, raising=False)


@pytest.fixture(autouse=True)
def _force_memory_tool_off_by_default(monkeypatch):
    """Memory-tool integration uses Anthropic's tool-loop API which
    most existing scripted-client tests don't implement.  Default the
    flag OFF so the responder takes the legacy single-shot path; the
    dedicated memory-tool integration suite opts in explicitly."""
    from app import config as _cfg
    monkeypatch.setattr(_cfg, "MEMORY_TOOL_ENABLED", False, raising=False)


def pytest_collection_modifyitems(config, items):
    """
    Skip ``integration`` tests unless the env var PROX_RUN_INTEGRATION=1 is
    set.  Keeps the default ``pytest`` invocation fast and offline.
    """
    import os

    if os.environ.get("PROX_RUN_INTEGRATION") == "1":
        return
    skip_integration = pytest.mark.skip(
        reason="integration tests disabled (set PROX_RUN_INTEGRATION=1 to run)"
    )
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip_integration)

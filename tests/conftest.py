"""
Top-level pytest fixtures for the Prox backend.

Most tests should not need Postgres, Weaviate, or the Anthropic API.  The
``integration`` marker is reserved for tests that require those services.
"""

from __future__ import annotations

import pytest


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


@pytest.fixture
def reset_reranker():
    """Clear the reranker singleton between tests that inject a fake scorer."""
    from app.services.retrieval import rerank as _rerank_mod
    _rerank_mod._reset_for_tests()
    yield
    _rerank_mod._reset_for_tests()

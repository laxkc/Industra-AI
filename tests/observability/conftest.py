"""Shared fixtures for tests/observability — mirrors the subset of
``tests/agents/conftest.py`` that the turn.trace integration tests
need (stub install + fake_retrieve + fake_llm).
"""

from __future__ import annotations

import sys
import types

import pytest


def _install_stubs() -> None:
    for name in ("anthropic", "psycopg"):
        if name not in sys.modules:
            sys.modules[name] = types.ModuleType(name)

    if "app.database" not in sys.modules or not hasattr(sys.modules["app.database"], "get_db"):
        db = types.ModuleType("app.database")

        class _Ctx:
            def __enter__(self):
                return types.SimpleNamespace(
                    execute=lambda *a, **k: types.SimpleNamespace(
                        fetchone=lambda: None, fetchall=lambda: [],
                    ),
                )

            def __exit__(self, *a):
                return False

        db.get_db = lambda: _Ctx()
        sys.modules["app.database"] = db

    if "app.services.embeddings.embedder" not in sys.modules or not hasattr(
        sys.modules.get("app.services.embeddings.embedder", types.ModuleType("")), "get_model"
    ):
        emb = types.ModuleType("app.services.embeddings.embedder")
        emb.get_model = lambda: types.SimpleNamespace(embed_query=lambda q: [0.0] * 8)
        sys.modules["app.services.embeddings.embedder"] = emb

    if "app.services.embeddings.weaviate_store" not in sys.modules or not hasattr(
        sys.modules.get("app.services.embeddings.weaviate_store", types.ModuleType("")), "search"
    ):
        wv = types.ModuleType("app.services.embeddings.weaviate_store")
        wv.search = lambda **kw: []
        sys.modules["app.services.embeddings.weaviate_store"] = wv


_install_stubs()


@pytest.fixture
def fake_retrieve(monkeypatch):
    from app.services.retrieval.types import RetrievalResult
    import app.services.retrieval.hybrid as hybrid

    default = [
        RetrievalResult(
            chunk_id="c1", chunk_type="text", page_number=7,
            section_heading="Specifications — MIG",
            text="Duty cycle of 25% at 200 A on 240 VAC.",
            image_path=None, rrf_score=0.12, semantic_rank=1, lexical_rank=None,
        ),
        RetrievalResult(
            chunk_id="c2", chunk_type="text", page_number=19,
            section_heading="Duty Cycle (Duration of Use)",
            text="Welder must rest 6 minutes after every 4 minutes of welding.",
            image_path=None, rrf_score=0.09, semantic_rank=2, lexical_rank=None,
        ),
        RetrievalResult(
            chunk_id="c3", chunk_type="text", page_number=20,
            section_heading="Duty Cycle (cont.)",
            text="Exceeding duty cycle triggers thermal cutoff.",
            image_path=None, rrf_score=0.07, semantic_rank=3, lexical_rank=None,
        ),
    ]

    def _call(*, query=None, document_id=None, top_k=10, **kw):
        return list(default)

    monkeypatch.setattr(hybrid, "retrieve", _call)
    return default


class _FakeClient:
    def __init__(self, response):
        self._response = response
        self.calls: list[tuple] = []

    def tool_call(self, system, user, tool, **kw):
        self.calls.append((system, user, tool, kw))
        if callable(self._response):
            return self._response(system, user, tool, **kw)
        return self._response


@pytest.fixture
def fake_llm(monkeypatch):
    from app.agents import _llm

    installed: list[_FakeClient] = []

    def _install(response):
        c = _FakeClient(response)
        _llm.set_client(c)
        installed.append(c)
        return c

    yield _install
    _llm.set_client(None)

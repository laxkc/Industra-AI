"""
Tests for gateway/middleware/auth.py — the public API-key middleware.

Per §4.7 of docs/backend-testing-plan.md and api.md §4:
  * When API_KEY_SECRET is unset (dev mode) every request passes through.
  * When set, every path except /api/health requires X-API-Key.
  * Invalid keys return 401 `invalid_api_key`; missing keys return 401
    `missing_api_key`.
  * OPTIONS (CORS preflight) always passes through.
"""

from __future__ import annotations

import importlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _build_app_with_secret(secret: str | None) -> FastAPI:
    """
    Stand up a tiny FastAPI app with `APIKeyMiddleware` wired in, using
    the given API_KEY_SECRET value.  We reload the config module so the
    module-level constant reflects the new env.
    """
    import os

    if secret is None:
        os.environ.pop("API_KEY_SECRET", None)
    else:
        os.environ["API_KEY_SECRET"] = secret

    # Force reload so `gateway.config.API_KEY_SECRET` is re-read.
    from gateway import config as _config
    from gateway.middleware import auth as _auth

    importlib.reload(_config)
    importlib.reload(_auth)

    app = FastAPI()
    app.add_middleware(_auth.APIKeyMiddleware)

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/sessions")
    def sessions():
        return []

    @app.post("/api/sessions")
    def create_session():
        return {"session_id": "s1"}

    return app


class TestDevMode:
    """API_KEY_SECRET unset → all requests pass through."""

    def test_health_passes(self):
        app = _build_app_with_secret(None)
        client = TestClient(app)
        assert client.get("/api/health").status_code == 200

    def test_protected_path_passes_without_header(self):
        app = _build_app_with_secret(None)
        client = TestClient(app)
        r = client.get("/api/sessions")
        assert r.status_code == 200
        assert r.json() == []

    def test_post_passes_without_header(self):
        app = _build_app_with_secret(None)
        client = TestClient(app)
        r = client.post("/api/sessions", json={})
        assert r.status_code == 200


class TestProdModeExempt:
    """API_KEY_SECRET set → /api/health is the only exempt path."""

    def test_health_passes_without_header(self):
        app = _build_app_with_secret("s3cret")
        client = TestClient(app)
        r = client.get("/api/health")
        assert r.status_code == 200


class TestProdModeRequireKey:
    """Every non-exempt path rejects missing / invalid keys."""

    def test_missing_key_returns_401_missing_api_key(self):
        app = _build_app_with_secret("s3cret")
        client = TestClient(app)
        r = client.get("/api/sessions")
        assert r.status_code == 401
        body = r.json()
        assert body["error"]["code"] == "missing_api_key"

    def test_empty_string_key_returns_missing_api_key(self):
        # Whitespace-only header is also treated as missing.
        app = _build_app_with_secret("s3cret")
        client = TestClient(app)
        r = client.get("/api/sessions", headers={"X-API-Key": "   "})
        assert r.status_code == 401
        body = r.json()
        assert body["error"]["code"] == "missing_api_key"

    def test_wrong_key_returns_401_invalid_api_key(self):
        app = _build_app_with_secret("s3cret")
        client = TestClient(app)
        r = client.get("/api/sessions", headers={"X-API-Key": "wrong"})
        assert r.status_code == 401
        body = r.json()
        assert body["error"]["code"] == "invalid_api_key"

    def test_correct_key_passes(self):
        app = _build_app_with_secret("s3cret")
        client = TestClient(app)
        r = client.get("/api/sessions", headers={"X-API-Key": "s3cret"})
        assert r.status_code == 200

    def test_post_with_correct_key_passes(self):
        app = _build_app_with_secret("s3cret")
        client = TestClient(app)
        r = client.post("/api/sessions", json={}, headers={"X-API-Key": "s3cret"})
        assert r.status_code == 200


class TestProdModeCorsPreflight:
    """OPTIONS preflights must pass through regardless of API_KEY_SECRET state."""

    def test_options_passes_without_header(self):
        app = _build_app_with_secret("s3cret")
        client = TestClient(app)
        # CORS preflight response codes depend on configured CORS middleware;
        # here we only assert the auth middleware does NOT reject with 401.
        r = client.options("/api/sessions", headers={"Origin": "http://localhost:3000"})
        assert r.status_code != 401


class TestAfterReset:
    """Reload cycles cleanly: toggling API_KEY_SECRET actually takes effect."""

    def test_can_toggle_dev_to_prod(self):
        # Dev mode first
        app_dev = _build_app_with_secret(None)
        client_dev = TestClient(app_dev)
        assert client_dev.get("/api/sessions").status_code == 200

        # Now switch to prod
        app_prod = _build_app_with_secret("sekr3t")
        client_prod = TestClient(app_prod)
        assert client_prod.get("/api/sessions").status_code == 401

    def teardown_method(self, method):
        # Leave env clean for the next test module.
        import os

        os.environ.pop("API_KEY_SECRET", None)

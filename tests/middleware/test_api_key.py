"""
Tests for app/middleware/api_key.py — the public API-key middleware.

Behaviour:
  * When API_KEY_SECRET is unset (dev mode) every request passes through.
  * When set, every path except /api/health requires X-API-Key.
  * Invalid keys return 401 `invalid_api_key`; missing/whitespace keys
    return 401 `missing_api_key`.
  * OPTIONS (CORS preflight) always passes through.
"""

from __future__ import annotations

import importlib
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _build_app_with_secret(secret: str | None) -> FastAPI:
    if secret is None:
        os.environ.pop("API_KEY_SECRET", None)
    else:
        os.environ["API_KEY_SECRET"] = secret

    # Reload so app.config.API_KEY_SECRET is re-read.
    from app import config as _config
    from app.middleware import api_key as _auth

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
    def test_health_passes(self):
        app = _build_app_with_secret(None)
        assert TestClient(app).get("/api/health").status_code == 200

    def test_protected_path_passes_without_header(self):
        app = _build_app_with_secret(None)
        r = TestClient(app).get("/api/sessions")
        assert r.status_code == 200
        assert r.json() == []

    def test_post_passes_without_header(self):
        app = _build_app_with_secret(None)
        assert TestClient(app).post("/api/sessions", json={}).status_code == 200


class TestProdMode:
    def test_health_exempt(self):
        app = _build_app_with_secret("s3cret")
        assert TestClient(app).get("/api/health").status_code == 200

    def test_missing_key_returns_missing_api_key(self):
        app = _build_app_with_secret("s3cret")
        r = TestClient(app).get("/api/sessions")
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "missing_api_key"

    def test_whitespace_key_returns_missing_api_key(self):
        app = _build_app_with_secret("s3cret")
        r = TestClient(app).get("/api/sessions", headers={"X-API-Key": "   "})
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "missing_api_key"

    def test_wrong_key_returns_invalid_api_key(self):
        app = _build_app_with_secret("s3cret")
        r = TestClient(app).get("/api/sessions", headers={"X-API-Key": "wrong"})
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "invalid_api_key"

    def test_correct_key_passes(self):
        app = _build_app_with_secret("s3cret")
        r = TestClient(app).get("/api/sessions", headers={"X-API-Key": "s3cret"})
        assert r.status_code == 200

    def test_post_with_correct_key_passes(self):
        app = _build_app_with_secret("s3cret")
        r = TestClient(app).post("/api/sessions", json={}, headers={"X-API-Key": "s3cret"})
        assert r.status_code == 200


class TestCorsPreflight:
    def test_options_is_not_rejected_by_auth(self):
        app = _build_app_with_secret("s3cret")
        r = TestClient(app).options(
            "/api/sessions", headers={"Origin": "http://localhost:3000"}
        )
        assert r.status_code != 401


class TestToggle:
    def test_can_toggle_dev_to_prod(self):
        assert TestClient(_build_app_with_secret(None)).get("/api/sessions").status_code == 200
        assert TestClient(_build_app_with_secret("sekr3t")).get("/api/sessions").status_code == 401

    def teardown_method(self, method):
        os.environ.pop("API_KEY_SECRET", None)


@pytest.fixture(autouse=True)
def _restore_env():
    original = os.environ.get("API_KEY_SECRET")
    yield
    if original is None:
        os.environ.pop("API_KEY_SECRET", None)
    else:
        os.environ["API_KEY_SECRET"] = original

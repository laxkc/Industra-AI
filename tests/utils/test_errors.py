"""
Tests for app/utils/errors.py — the canonical error envelope.

Every 4xx/5xx response body must look like
``{"error": {"code": "...", "message": "..."}}`` per docs/api.md §5.
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.utils.errors import register_error_handlers


def _app() -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/boom-400")
    def _b400():
        raise HTTPException(status_code=400, detail="bad input")

    @app.get("/boom-404")
    def _b404():
        raise HTTPException(status_code=404, detail="nope")

    @app.get("/boom-415")
    def _b415():
        raise HTTPException(status_code=415, detail="bad mime")

    @app.get("/boom-passthrough")
    def _passthrough():
        raise HTTPException(
            status_code=409,
            detail={"error": {"code": "custom", "message": "already there"}},
        )

    return app


class TestHttpExceptionEnvelope:
    def test_400_maps_to_bad_request(self):
        r = TestClient(_app()).get("/boom-400")
        assert r.status_code == 400
        assert r.json() == {"error": {"code": "bad_request", "message": "bad input"}}

    def test_404_maps_to_not_found(self):
        r = TestClient(_app()).get("/boom-404")
        assert r.status_code == 404
        assert r.json() == {"error": {"code": "not_found", "message": "nope"}}

    def test_415_maps_to_unsupported_media_type(self):
        r = TestClient(_app()).get("/boom-415")
        assert r.status_code == 415
        assert r.json()["error"]["code"] == "unsupported_media_type"

    def test_already_enveloped_detail_passes_through(self):
        r = TestClient(_app()).get("/boom-passthrough")
        assert r.status_code == 409
        assert r.json() == {"error": {"code": "custom", "message": "already there"}}


class TestNotFoundFallback:
    def test_unmatched_route_returns_envelope(self):
        r = TestClient(_app()).get("/no-such-route")
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "not_found"

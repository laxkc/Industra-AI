"""
Tests for gateway/utils/errors.py — error envelope normalisation.

Per §4.7 of docs/backend-testing-plan.md: every 4xx/5xx response must
arrive at the browser in the `{"error": {"code", "message"}}` shape.
These tests cover the full matrix from api.md §13 plus the transport-
failure branches in `backend_error()`.
"""

from __future__ import annotations

import httpx
import pytest

from gateway.utils.errors import backend_error, normalize_response_body


def _response(status: int, body: object, *, content_type: str = "application/json") -> httpx.Response:
    """Build a httpx.Response with a JSON (or plain) body for testing."""
    import json as _json

    if content_type == "application/json":
        content = _json.dumps(body).encode()
    else:
        content = str(body).encode()
    return httpx.Response(
        status_code=status,
        content=content,
        headers={"content-type": content_type},
    )


# ── 2xx passthrough ─────────────────────────────────────────────────────────


class TestNormalizeSuccessPassthrough:
    """2xx responses must pass through unchanged (no envelope injected)."""

    def test_200_json_object_unchanged(self):
        resp = _response(200, {"session_id": "abc", "display_name": "x"})
        assert normalize_response_body(resp) == {"session_id": "abc", "display_name": "x"}

    def test_200_json_array_unchanged(self):
        resp = _response(200, [{"id": "1"}, {"id": "2"}])
        assert normalize_response_body(resp) == [{"id": "1"}, {"id": "2"}]

    def test_201_created_passes_through(self):
        resp = _response(201, {"document_id": "doc-1"})
        assert normalize_response_body(resp) == {"document_id": "doc-1"}

    def test_202_accepted_passes_through(self):
        resp = _response(202, {"job_id": "job-1", "status": "queued"})
        assert normalize_response_body(resp) == {"job_id": "job-1", "status": "queued"}

    def test_empty_body_returns_none(self):
        resp = httpx.Response(status_code=204)
        assert normalize_response_body(resp) is None


# ── Error-code mapping per api.md §13 ───────────────────────────────────────


class TestNormalizeErrorCodeMapping:
    """Every documented HTTP status → its error.code mapping."""

    @pytest.mark.parametrize(
        "status,expected_code",
        [
            (400, "bad_request"),
            (401, "unauthorized"),
            (403, "forbidden"),
            (404, "not_found"),
            (409, "conflict"),
            (415, "unsupported_media_type"),
            (422, "unprocessable"),
        ],
    )
    def test_status_maps_to_code(self, status: int, expected_code: str):
        resp = _response(status, {"detail": "Some message"})
        body = normalize_response_body(resp)
        assert body == {"error": {"code": expected_code, "message": "Some message"}}

    def test_500_with_detail_falls_to_backend_error(self):
        resp = _response(500, {"detail": "Internal server error"})
        body = normalize_response_body(resp)
        assert body["error"]["code"] == "backend_error"
        assert body["error"]["message"] == "Internal server error"

    def test_503_falls_to_backend_error(self):
        # Note: the `backend_unavailable` code comes from transport-level
        # exceptions via `backend_error(exc)`, not from a 503 HTTP body.
        # A 503 from the app upstream still gets `backend_error` here.
        resp = _response(503, {"detail": "Out of service"})
        body = normalize_response_body(resp)
        assert body["error"]["code"] == "backend_error"
        assert body["error"]["message"] == "Out of service"


# ── Already-normalised bodies are forwarded as-is ───────────────────────────


class TestAlreadyNormalisedForwarding:
    """Bodies already in the gateway shape must pass through unchanged."""

    def test_already_enveloped_body_forwarded(self):
        envelope = {"error": {"code": "not_found", "message": "Session not found"}}
        resp = _response(404, envelope)
        assert normalize_response_body(resp) == envelope

    def test_already_enveloped_with_extra_fields_forwarded(self):
        # The resolver accepts any dict whose `error` is a dict; extra
        # fields (e.g., trace_id) are preserved as passthrough.
        envelope = {
            "error": {"code": "conflict", "message": "Phase 4 not complete"},
            "trace_id": "abc-123",
        }
        resp = _response(409, envelope)
        assert normalize_response_body(resp) == envelope


# ── Malformed upstream bodies ───────────────────────────────────────────────


class TestMalformedUpstream:
    """When the backend returns something unparseable, still produce a clean envelope."""

    def test_4xx_non_json_body_becomes_backend_error(self):
        resp = _response(502, "<html>nginx error</html>", content_type="text/html")
        body = normalize_response_body(resp)
        assert body["error"]["code"] == "backend_error"
        assert "nginx" in body["error"]["message"]

    def test_5xx_empty_string_body_becomes_backend_error(self):
        resp = httpx.Response(status_code=500, content=b" ", headers={"content-type": "text/plain"})
        body = normalize_response_body(resp)
        # The resolver treats b" " as truthy content; but json parse fails
        # so it falls through to the text-body branch.
        assert body["error"]["code"] == "backend_error"

    def test_4xx_json_array_body_falls_to_str(self):
        resp = _response(400, ["a", "b"])
        body = normalize_response_body(resp)
        # detail is missing because the body isn't a dict; str(body) is the fallback.
        assert body["error"]["code"] == "bad_request"
        assert body["error"]["message"] == "['a', 'b']"

    def test_4xx_json_scalar_body_falls_to_str(self):
        resp = _response(400, "just a string")
        body = normalize_response_body(resp)
        assert body["error"]["code"] == "bad_request"
        assert body["error"]["message"] == "just a string"


# ── Transport-level exceptions (backend_error helper) ───────────────────────


class TestBackendErrorExceptions:
    """`backend_error(exc)` maps transport-level failures to the documented codes."""

    def test_connect_error_is_503_backend_unavailable(self):
        exc = httpx.ConnectError("connection refused")
        resp = backend_error(exc)
        assert resp.status_code == 503
        body = resp.body.decode() if isinstance(resp.body, bytes) else resp.body
        assert '"code":"backend_unavailable"' in body

    def test_timeout_is_504_backend_timeout(self):
        exc = httpx.ConnectTimeout("timeout")
        resp = backend_error(exc)
        assert resp.status_code == 504
        body = resp.body.decode() if isinstance(resp.body, bytes) else resp.body
        assert '"code":"backend_timeout"' in body

    def test_read_timeout_is_504_backend_timeout(self):
        exc = httpx.ReadTimeout("read timed out")
        resp = backend_error(exc)
        assert resp.status_code == 504

    def test_generic_exception_is_502_bad_gateway(self):
        exc = RuntimeError("unexpected")
        resp = backend_error(exc)
        assert resp.status_code == 502
        body = resp.body.decode() if isinstance(resp.body, bytes) else resp.body
        assert '"code":"bad_gateway"' in body


# ── Envelope shape invariants ───────────────────────────────────────────────


class TestEnvelopeShapeInvariants:
    """Every error body this module produces must be a well-formed envelope."""

    @pytest.mark.parametrize("status", [400, 401, 403, 404, 409, 415, 422, 500, 503])
    def test_error_envelope_has_code_and_message(self, status: int):
        resp = _response(status, {"detail": "X"})
        body = normalize_response_body(resp)
        assert isinstance(body, dict)
        assert "error" in body
        assert isinstance(body["error"], dict)
        assert "code" in body["error"]
        assert "message" in body["error"]
        assert isinstance(body["error"]["code"], str)
        assert isinstance(body["error"]["message"], str)

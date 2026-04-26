"""Shared mismatch-logging utilities for the artifact normalisers."""
from __future__ import annotations

import json
import logging
from typing import Any


logger = logging.getLogger(__name__)


def _describe(x: Any) -> str:
    if x is None:
        return "None"
    if isinstance(x, dict):
        keys = list(x.keys())[:5]
        return f"dict(keys={keys})"
    return type(x).__name__


def _log_mismatch(output_type: str, *, expected: str, got: str) -> None:
    """Two-channel write — stdlib logger (caplog-visible in tests) plus a
    raw stdout line tagged ``[prox:error]`` so observability dashboards
    can count shape mismatches without parsing log records."""
    body = json.dumps({
        "code":        "artifact_shape_mismatch",
        "output_type": output_type,
        "expected":    expected,
        "got":         got,
        "source":      "artifact_normalise",
    })
    logger.warning(
        "artifact_shape_mismatch output_type=%s expected=%s got=%s",
        output_type, expected, got,
    )
    print(f"[prox:error] {body}")

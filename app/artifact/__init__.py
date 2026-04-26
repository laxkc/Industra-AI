"""Canonical artifact-shape normaliser package.

The responder and persistence path route every ``artifact_payload``
through this module so downstream consumers (Pydantic schema, frontend
renderer, history hydrator) see the canonical shape from
``docs/api.md §6.6``:

  - ``flowchart`` / ``diagram`` / ``text`` → ``content`` is a ``str``
  - ``calculator`` / ``configurator`` / ``card`` / ``table`` → ``content`` is a ``dict``

Claude's tool-use channel forces ``artifact_payload`` to be an object,
so string-shape variants arrive wrapped as ``{"content": "..."}``,
``{"mermaid": "..."}``, or ``{"source": "..."}``. The normaliser
unwraps any of these into the canonical string.

When the payload can't be unwrapped (e.g. ``content`` is an int), the
normaliser returns an empty canonical value (``""`` or ``{}``) and
logs ``[prox:error] code=artifact_shape_mismatch`` so dashboards can
count prompt drift.
"""
# ruff: noqa: F401
from __future__ import annotations

from .normalise import (
    _STRING_FALLBACK_KEYS,
    _SVG_BLOCK_RE,
    _SVG_OPEN_RE,
    _VIEWBOX_ATTR_RE,
    _coalesce_svg_roots,
    _normalise_dict,
    _normalise_string,
    _normalise_table_payload,
    normalise_artifact,
)
from .shape import (
    _DICT_VARIANTS,
    _STRING_VARIANTS,
    payload_matches_output_type,
    shape_for_output_type,
)


__all__ = [
    "normalise_artifact",
    "shape_for_output_type",
    "payload_matches_output_type",
]

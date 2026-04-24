"""Phase T regression — pydantic ``Artifact.content`` accepts both
the canonical shapes documented in ``docs/api.md §6.6``:

  - string for flowchart / diagram / text
  - dict for calculator / configurator / card

Pre-Phase-T the field was typed ``str`` and any dict-shape artifact
(typed-dict payloads from Phase 4) 500'd on reload through the
``/sessions/:id/queries`` endpoint.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.query import Artifact


def test_accepts_string_content_for_flowchart():
    a = Artifact(
        artifact_type="flowchart",
        title="Welder setup",
        content="flowchart TD; A[Unbox]-->B[Power]",
    )
    assert isinstance(a.content, str)
    assert a.content.startswith("flowchart TD")


def test_accepts_string_content_for_diagram_and_text():
    for artifact_type in ("diagram", "text"):
        a = Artifact(
            artifact_type=artifact_type, title="t",
            content="graph LR; A-->B",
        )
        assert isinstance(a.content, str)


def test_accepts_dict_content_for_calculator():
    a = Artifact(
        artifact_type="calculator",
        title="Duty cycle",
        content={"duty_cycle_percent": 25, "current_amps": 200},
    )
    assert isinstance(a.content, dict)
    assert a.content["duty_cycle_percent"] == 25


def test_accepts_dict_content_for_configurator_and_card():
    Artifact(
        artifact_type="configurator",
        title="MIG", content={"process": "MIG"},
    )
    Artifact(
        artifact_type="card",
        title="Specs",
        content={"title": "Specs", "rows": [{"label": "x", "value": "1"}]},
    )


def test_accepts_table_dict_content():
    """Phase U — table content is a dict matching the canonical shape."""
    a = Artifact(
        artifact_type="table",
        title="MIG vs TIG vs Stick",
        content={
            "title": "MIG vs TIG vs Stick",
            "columns": ["Process", "Max A"],
            "rows": [["MIG", "220"], ["TIG", "175"]],
        },
    )
    assert isinstance(a.content, dict)
    assert a.content["columns"] == ["Process", "Max A"]


@pytest.mark.parametrize("bad_value", [
    42,             # int — not string, not dict
    3.14,           # float
    True,           # bool (pydantic treats separately from int)
    ["a", "b"],     # list
])
def test_rejects_non_string_non_dict_content(bad_value):
    """Widening to ``str | dict`` is intentional; everything else stays
    rejected so future drift fails at this boundary, not downstream."""
    with pytest.raises(ValidationError):
        Artifact(artifact_type="flowchart", title="x", content=bad_value)

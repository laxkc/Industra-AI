"""Phase W-12 — structural validators (Mermaid + SVG).

Pins the three validators' quality floors + reason codes.  Full
integration (via ``verify()``) is covered by
``test_verifier_generative_grounding.py``; here we isolate each
validator so a regression tells you exactly which check fired.

Reason code catalogue (kept in sync with
``docs/web-refactor-plan-v4.md §17.6``):

  flowchart_invalid_source
  flowchart_too_sparse:<n>
  flowchart_too_dense:<n>
  flowchart_orphan_node:<id>
  flowchart_dead_end:<id>
  flowchart_label_too_long:<id>
  structural_invalid_source
  structural_too_sparse:<n>
  structural_too_dense:<n>
  structural_edge_unlabeled:<from>-><to>
  structural_orphan_node:<id>
  spatial_invalid_svg
  spatial_unbounded_viewbox
  spatial_primitives_too_few:<n>
  spatial_label_count_zero
"""

from __future__ import annotations

import pytest

from app.agents import verifier_agent as ver


# ── Mermaid parser (extractor) ─────────────────────────────────────────────

def test_parser_strips_brackets_before_edge_scan():
    """Edge scanning must succeed on a source whose ids carry
    ``[Label]`` blocks — the parser strips bracket content first
    so ``A[Foo]-->B[Bar]`` still yields one edge A→B."""
    nodes, edges = ver._parse_mermaid_graph(
        "graph LR; A[Foo]-->|to|B[Bar]"
    )
    assert set(nodes.keys()) == {"A", "B"}
    assert nodes["A"] == "Foo"
    assert nodes["B"] == "Bar"
    assert edges == [("A", "to", "B")]


def test_parser_captures_unlabeled_edges():
    nodes, edges = ver._parse_mermaid_graph("graph LR; A-->B")
    assert edges == [("A", "", "B")]
    # Endpoints registered even without bracket decls.
    assert set(nodes.keys()) == {"A", "B"}


def test_parser_handles_multiple_node_shapes():
    """Mermaid supports [rect], (rounded), ((double)), {diamond},
    [[subroutine]].  Parser captures labels from any of them."""
    nodes, _ = ver._parse_mermaid_graph(
        "graph LR; A[Rect]-->B(Round)-->C{Diamond}-->D((Double))-->E[[Sub]]"
    )
    assert nodes["A"] == "Rect"
    assert nodes["B"] == "Round"
    assert nodes["C"] == "Diamond"
    assert nodes["D"] == "Double"
    assert nodes["E"] == "Sub"


# ── _validate_flowchart_structure ──────────────────────────────────────────

def _linear_flowchart(n: int) -> str:
    """Return a linear chain of ``n`` labelled nodes."""
    segments = [f"N{i}[Step {i}]" for i in range(n)]
    return "flowchart TD; " + "-->".join(segments)


def test_flowchart_valid_6_nodes_passes():
    ok, reason = ver._validate_flowchart_structure(_linear_flowchart(6))
    assert ok is True
    assert reason == ""


@pytest.mark.parametrize("n", [0, 1, 2, 3, 5])
def test_flowchart_too_sparse_rejected(n: int):
    ok, reason = ver._validate_flowchart_structure(_linear_flowchart(n) if n else "flowchart TD;")
    assert ok is False
    if n == 0:
        assert reason == "flowchart_invalid_source" or reason.startswith("flowchart_too_sparse")
    else:
        assert reason == f"flowchart_too_sparse:{n}"


def test_flowchart_too_dense_rejected():
    ok, reason = ver._validate_flowchart_structure(_linear_flowchart(15))
    assert ok is False
    assert reason == "flowchart_too_dense:15"


def test_flowchart_orphan_node_rejected():
    """Node declared with a label but never on any edge is an orphan."""
    src = (
        "flowchart TD; "
        "A[A]-->B[B]-->C[C]-->D[D]-->E[E]-->F[F]; "
        "ORPHAN[Orphan Node]"
    )
    ok, reason = ver._validate_flowchart_structure(src)
    assert ok is False
    assert reason == "flowchart_orphan_node:ORPHAN"


def test_flowchart_dead_end_rejected():
    """Non-terminal node with no outgoing edge.  ``MID`` sits in the
    middle of the chain but has no outgoing edge — dead end."""
    src = (
        "flowchart TD; "
        "A[A]-->B[B]-->C[C]-->D[D]-->E[E]-->F[F]; "
        "C-->DEADX[Dead End]; "
        "E-->TERM[Terminal]"
    )
    # "TERM" is picked as terminal (last declared); "DEADX" has no
    # outgoing edge and isn't terminal → dead-end.
    ok, reason = ver._validate_flowchart_structure(src)
    assert ok is False
    # Could flag DEADX or MID; pin deterministic behaviour below.
    assert reason.startswith("flowchart_dead_end:")


def test_flowchart_label_too_long_rejected():
    long_label = "one two three four five six seven eight nine ten"
    src = (
        "flowchart TD; "
        f"A[Step]-->B[Next]-->C[{long_label}]-->D[D]-->E[E]-->F[F]"
    )
    ok, reason = ver._validate_flowchart_structure(src)
    assert ok is False
    assert reason == "flowchart_label_too_long:C"


def test_flowchart_empty_source_rejected():
    ok, reason = ver._validate_flowchart_structure("")
    assert ok is False
    assert reason == "flowchart_invalid_source"


# ── _validate_structural_diagram ───────────────────────────────────────────

def test_structural_valid_4_nodes_with_labeled_edges_passes():
    src = (
        "graph LR; "
        "PS[Power Source]-->|feeds|WF[Wire Feeder]"
        "-->|feeds|GN[Gun]-->|grounds via|WP[Workpiece]"
    )
    ok, reason = ver._validate_structural_diagram(src)
    assert ok is True
    assert reason == ""


@pytest.mark.parametrize("n", [1, 2, 3])
def test_structural_too_sparse_rejected(n: int):
    # Build a mini-graph of n nodes, linear chain.
    segs = [f"N{i}[Name {i}]" for i in range(n)]
    edges = "-->|e|".join(segs) if n > 1 else segs[0]
    src = f"graph LR; {edges}"
    ok, reason = ver._validate_structural_diagram(src)
    assert ok is False
    assert reason == f"structural_too_sparse:{n}"


def test_structural_too_dense_rejected():
    # 13 nodes (> max 12).
    segs = [f"N{i}[Name {i}]" for i in range(13)]
    src = "graph LR; " + "-->|e|".join(segs)
    ok, reason = ver._validate_structural_diagram(src)
    assert ok is False
    assert reason == "structural_too_dense:13"


def test_structural_edge_unlabeled_rejected():
    """Even one unlabelled edge fails the structural contract —
    relationship verbs are mandatory."""
    src = (
        "graph LR; "
        "PS[Power Source]-->WF[Wire Feeder]"  # no |verb| here
        "-->|feeds|GN[Gun]-->|grounds|WP[Workpiece]"
    )
    ok, reason = ver._validate_structural_diagram(src)
    assert ok is False
    assert reason == "structural_edge_unlabeled:PS->WF"


def test_structural_orphan_node_rejected():
    src = (
        "graph LR; "
        "A[A]-->|e|B[B]-->|e|C[C]-->|e|D[D]; "
        "ORPHAN[Alone]"
    )
    ok, reason = ver._validate_structural_diagram(src)
    assert ok is False
    assert reason == "structural_orphan_node:ORPHAN"


def test_structural_empty_source_rejected():
    ok, reason = ver._validate_structural_diagram("")
    assert ok is False
    assert reason == "structural_invalid_source"


# ── _validate_spatial_diagram ──────────────────────────────────────────────

_GOOD_SVG = (
    "<svg viewBox='0 0 400 300' xmlns='http://www.w3.org/2000/svg'>"
    "<line x1='0' y1='250' x2='400' y2='250' stroke='black'/>"
    "<rect x='10' y='10' width='20' height='20' fill='gray'/>"
    "<text x='20' y='280'>Workpiece</text>"
    "</svg>"
)


def test_spatial_valid_svg_passes():
    ok, reason = ver._validate_spatial_diagram(_GOOD_SVG)
    assert ok is True
    assert reason == ""


def test_spatial_not_svg_rejected():
    ok, reason = ver._validate_spatial_diagram("<html><body>not SVG</body></html>")
    assert ok is False
    assert reason == "spatial_invalid_svg"


def test_spatial_missing_viewbox_rejected():
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg'>"
        "<rect x='0' y='0' width='10' height='10'/>"
        "<rect x='20' y='0' width='10' height='10'/>"
        "<text>label</text>"
        "</svg>"
    )
    ok, reason = ver._validate_spatial_diagram(svg)
    assert ok is False
    assert reason == "spatial_unbounded_viewbox"


def test_spatial_zero_area_viewbox_rejected():
    svg = (
        "<svg viewBox='0 0 0 300'>"
        "<line x1='0' y1='0' x2='1' y2='1'/>"
        "<rect x='0' y='0' width='1' height='1'/>"
        "<text>x</text>"
        "</svg>"
    )
    ok, reason = ver._validate_spatial_diagram(svg)
    assert ok is False
    assert reason == "spatial_unbounded_viewbox"


def test_spatial_primitives_too_few_rejected():
    svg = (
        "<svg viewBox='0 0 400 300'>"
        "<line x1='0' y1='0' x2='10' y2='10'/>"  # only one primitive
        "<text>label</text>"
        "</svg>"
    )
    ok, reason = ver._validate_spatial_diagram(svg)
    assert ok is False
    assert reason == "spatial_primitives_too_few:1"


def test_spatial_zero_text_labels_rejected():
    svg = (
        "<svg viewBox='0 0 400 300'>"
        "<rect x='0' y='0' width='10' height='10'/>"
        "<rect x='20' y='0' width='10' height='10'/>"
        "</svg>"
    )
    ok, reason = ver._validate_spatial_diagram(svg)
    assert ok is False
    assert reason == "spatial_label_count_zero"


def test_spatial_malformed_viewbox_rejected():
    svg = (
        "<svg viewBox='not numbers at all'>"
        "<rect x='0' y='0' width='10' height='10'/>"
        "<text>x</text>"
        "</svg>"
    )
    ok, reason = ver._validate_spatial_diagram(svg)
    assert ok is False
    assert reason == "spatial_unbounded_viewbox"


def test_spatial_empty_source_rejected():
    ok, _ = ver._validate_spatial_diagram("")
    assert ok is False


# ── Dispatcher ──────────────────────────────────────────────────────────────

def test_dispatcher_picks_flowchart_validator():
    from app.schemas.agent import (
        Intent, OutputType, Plan, Response, Citation,
    )
    plan = Plan(
        intent=Intent.TROUBLESHOOTING,
        output_type=OutputType.FLOWCHART,
        skill="troubleshooting.md",
        confidence=0.85,
        expected_artifact_type=OutputType.FLOWCHART,
    )
    response = Response(
        answer_text="x",
        citations=[Citation(page=1, section="x")],
        artifact_payload=_linear_flowchart(3),  # too sparse
    )
    ok, reason = ver._subtype_structural_check(response, plan)
    assert ok is False
    assert reason.startswith("flowchart_too_sparse")


def test_dispatcher_picks_spatial_validator():
    from app.schemas.agent import (
        Intent, OutputType, Plan, Response, Citation,
    )
    plan = Plan(
        intent=Intent.SETUP,
        output_type=OutputType.DIAGRAM_SPATIAL,
        skill="diagram_spatial.md",
        confidence=0.85,
        expected_artifact_type=OutputType.DIAGRAM_SPATIAL,
    )
    response = Response(
        answer_text="x",
        citations=[Citation(page=1, section="x")],
        artifact_payload="not an svg at all",
    )
    ok, reason = ver._subtype_structural_check(response, plan)
    assert ok is False
    assert reason == "spatial_invalid_svg"


def test_dispatcher_skips_non_generative_types():
    """Tables / cards / calculators / text turns aren't structurally
    validated — their shape is already enforced by the normaliser."""
    from app.schemas.agent import (
        Intent, OutputType, Plan, Response, Citation,
    )
    for ot in (OutputType.TABLE, OutputType.CARD, OutputType.CALCULATOR, OutputType.TEXT):
        plan = Plan(
            intent=Intent.SPECS,
            output_type=ot,
            skill="specs.md",
            confidence=0.85,
            expected_artifact_type=ot,
        )
        response = Response(
            answer_text="x",
            citations=[Citation(page=1, section="x")],
            artifact_payload={"anything": "goes"} if ot != OutputType.TEXT else None,
        )
        ok, reason = ver._subtype_structural_check(response, plan)
        assert ok is True, f"ot={ot} should pass through"


def test_dispatcher_passes_when_no_expected_type():
    """Plans without an expected_artifact_type — or with an empty
    payload — skip the check (shape_check handles missing-payload)."""
    from app.schemas.agent import (
        Intent, OutputType, Plan, Response, Citation,
    )
    plan = Plan(
        intent=Intent.GENERAL,
        output_type=OutputType.TEXT,
        skill="general.md",
        confidence=0.85,
        expected_artifact_type=None,
    )
    response = Response(
        answer_text="x",
        citations=[Citation(page=1, section="x")],
        artifact_payload=None,
    )
    ok, _ = ver._subtype_structural_check(response, plan)
    assert ok is True

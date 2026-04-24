"""Backend Mermaid normaliser — tiered repair tests.

Sister suite to ``test_svg_normaliser.py``.  Locks each tier's
contract so the apostrophe-in-label class of failure (and its
neighbours) can't recur silently.
"""

from __future__ import annotations

from app.mermaid_normaliser import normalise_mermaid, NODE_CAPS


def _flowchart(body: str) -> str:
    return f"flowchart TD\n{body}"


# ── Tier 1 — preprocessing ─────────────────────────────────────────────────

class TestPreprocess:
    def test_strips_markdown_fences(self):
        src = "```mermaid\nflowchart TD\n  a-->b\n  a[\"A\"]\n  b[\"B\"]\n```"
        cleaned, tags = normalise_mermaid(src)
        assert "stripped_fences" in tags
        assert cleaned.startswith("flowchart TD")
        assert "```" not in cleaned

    def test_restores_escaped_newlines(self):
        src = "flowchart TD\\n  a-->b\\n  a[\"A\"]\\n  b[\"B\"]"
        cleaned, tags = normalise_mermaid(src)
        assert "unescaped_newlines" in tags
        assert "\n" in cleaned

    def test_strips_bom(self):
        src = "\ufefffloweird"  # placeholder BOM stripped, body invalid
        cleaned, tags = normalise_mermaid(src)
        assert "stripped_bom" in tags


# ── Tier 2 — header ────────────────────────────────────────────────────────

class TestHeader:
    def test_unknown_declaration_is_unrecoverable(self):
        src = "flowwchart TD\n  a-->b"     # typo
        cleaned, tags = normalise_mermaid(src)
        assert cleaned == ""
        assert any(t.startswith("unrecoverable") for t in tags)

    def test_injects_flowchart_when_arrows_present_but_no_header(self):
        src = "  a-->b\n  a[\"A\"]\n  b[\"B\"]"
        cleaned, tags = normalise_mermaid(src)
        assert "injected_header" in tags
        assert cleaned.startswith("flowchart TD")

    def test_preserves_known_header(self):
        src = _flowchart('  a-->b\n  a["A"]\n  b["B"]')
        cleaned, tags = normalise_mermaid(src)
        assert cleaned.startswith("flowchart TD")
        assert "injected_header" not in tags


# ── Tier 3 — label sanitisation (the apostrophe bug) ──────────────────────

class TestLabelSanitisation:
    def test_apostrophe_in_node_label_is_escaped(self):
        src = _flowchart('  a-->b\n  a["Bird\'s Nest"]\n  b["Other"]')
        cleaned, tags = normalise_mermaid(src)
        assert cleaned
        assert "escaped_label_apostrophe" in tags
        assert "&apos;" in cleaned
        assert "'" not in cleaned

    def test_apostrophe_in_edge_label_is_escaped(self):
        src = _flowchart(
            '  a-->|doesn\'t feed| b\n  a["A"]\n  b["B"]',
        )
        cleaned, tags = normalise_mermaid(src)
        assert cleaned
        assert "escaped_label_apostrophe" in tags
        assert "&apos;t feed" in cleaned

    def test_pipe_inside_node_label_is_replaced(self):
        src = _flowchart('  a-->b\n  a["Output | Status"]\n  b["B"]')
        cleaned, tags = normalise_mermaid(src)
        assert cleaned
        assert "replaced_label_pipe" in tags
        assert "Output / Status" in cleaned

    def test_already_encoded_entity_is_idempotent(self):
        src = _flowchart('  a-->b\n  a["Bird&apos;s Nest"]\n  b["B"]')
        cleaned, tags = normalise_mermaid(src)
        assert cleaned
        assert "escaped_label_apostrophe" not in tags
        assert "&amp;apos;" not in cleaned    # no double-encoding

    def test_clean_input_passes_through_with_no_label_tags(self):
        src = _flowchart('  a-->b\n  a["Birds Nest"]\n  b["B"]')
        cleaned, tags = normalise_mermaid(src)
        assert cleaned
        assert "escaped_label_apostrophe" not in tags
        assert "escaped_label_quote" not in tags


# ── Tier 4 — structural gate ──────────────────────────────────────────────

class TestStructuralGate:
    def test_flowchart_with_no_edges_is_rejected(self):
        src = _flowchart('  a["A"]\n  b["B"]')   # nodes only, no arrows
        cleaned, tags = normalise_mermaid(src)
        assert cleaned == ""
        assert any("no_edges" in t for t in tags)

    def test_duplicate_node_id_is_rejected(self):
        src = _flowchart('  a-->b\n  a["First"]\n  a["Second"]')
        cleaned, tags = normalise_mermaid(src)
        assert cleaned == ""
        assert any("duplicate_id" in t for t in tags)


# ── Tier 5 — security ─────────────────────────────────────────────────────

class TestSecurity:
    def test_strips_javascript_click_directive(self):
        src = (
            _flowchart('  a-->b\n  a["A"]\n  b["B"]') +
            '\n  click a "javascript:alert(1)"'
        )
        cleaned, tags = normalise_mermaid(src)
        assert cleaned
        assert "javascript" not in cleaned.lower()
        assert "stripped_directive:click" in tags

    def test_keeps_http_click_directive(self):
        src = (
            _flowchart('  a-->b\n  a["A"]\n  b["B"]') +
            '\n  click a "https://example.com"'
        )
        cleaned, _ = normalise_mermaid(src)
        assert "https://example.com" in cleaned

    def test_strips_init_directive_override(self):
        src = (
            "%%{init: {'theme':'dark'}}%%\n" +
            _flowchart('  a-->b\n  a["A"]\n  b["B"]')
        )
        cleaned, tags = normalise_mermaid(src)
        assert cleaned
        assert "%%{init" not in cleaned
        assert "stripped_directive:init" in tags


# ── Empty / unrecoverable ─────────────────────────────────────────────────

class TestUnrecoverable:
    def test_empty_string(self):
        cleaned, tags = normalise_mermaid("")
        assert cleaned == ""
        assert "empty_source" in tags

    def test_whitespace_only(self):
        cleaned, tags = normalise_mermaid("   \n  \n")
        assert cleaned == ""
        assert "empty_source" in tags


# ── Tier 4 extensions — node-count cap, forbidden shapes, dangling refs ───
# These three checks were added in the bloat-fix refactor (the response to
# the 47-node troubleshooting flowchart that broke the live UI).

class TestNodeCountCap:
    def _build(self, n: int) -> str:
        # n nodes: ``a0 --> a1 --> ... --> a{n-1}`` chain, all declared.
        ids = [f"a{i}" for i in range(n)]
        decl_lines = "\n".join(f'  {nid}["node {nid}"]' for nid in ids)
        edge_lines = "\n".join(f"  {ids[i]} --> {ids[i+1]}" for i in range(n - 1))
        return f"flowchart TD\n{decl_lines}\n{edge_lines}"

    def test_drill_down_cap_is_14(self):
        assert NODE_CAPS["drill_down"] == 14

    def test_overview_cap_is_10(self):
        assert NODE_CAPS["overview"] == 10

    def test_overview_mode_rejects_11_nodes(self):
        cleaned, tags = normalise_mermaid(self._build(11), mode="overview")
        assert cleaned == ""
        assert any(t.startswith("unrecoverable:too_many_nodes") for t in tags)

    def test_drill_down_mode_rejects_15_nodes(self):
        cleaned, tags = normalise_mermaid(self._build(15), mode="drill_down")
        assert cleaned == ""
        assert any(t.startswith("unrecoverable:too_many_nodes") for t in tags)

    def test_overview_mode_accepts_at_cap(self):
        cleaned, tags = normalise_mermaid(self._build(10), mode="overview")
        assert cleaned
        assert not any(t.startswith("unrecoverable:too_many_nodes") for t in tags)

    def test_no_mode_means_no_cap(self):
        # Same input + no mode = no enforcement.  Used by callers
        # who don't classify the question.
        cleaned, tags = normalise_mermaid(self._build(30), mode=None)
        assert cleaned
        assert not any(t.startswith("unrecoverable:too_many_nodes") for t in tags)


class TestForbiddenShapes:
    def test_stadium_rejected(self):
        src = _flowchart('  a-->b\n  a(["Start"])\n  b["B"]')
        cleaned, tags = normalise_mermaid(src)
        assert cleaned == ""
        assert any("forbidden_shape:stadium" in t for t in tags)

    def test_double_circle_rejected(self):
        src = _flowchart('  a-->b\n  a((center))\n  b["B"]')
        cleaned, tags = normalise_mermaid(src)
        assert cleaned == ""
        assert any("forbidden_shape:double_circle" in t for t in tags)

    def test_asymmetric_rejected(self):
        src = _flowchart('  a-->b\n  a>"Asym"]\n  b["B"]')
        cleaned, tags = normalise_mermaid(src)
        assert cleaned == ""
        assert any("forbidden_shape:asymmetric" in t for t in tags)


class TestDanglingReference:
    def test_target_id_never_defined_is_rejected(self):
        # ``orphan`` referenced as target, never declared.
        src = _flowchart('  a-->orphan\n  a["A"]')
        cleaned, tags = normalise_mermaid(src)
        assert cleaned == ""
        assert any("dangling_reference" in t for t in tags)

    def test_inline_target_declaration_counts_as_defined(self):
        # ``b["B"]`` inline on the right side of the edge — Mermaid
        # treats this as a declaration, so we must accept it.
        src = _flowchart('  a-->b["B"]\n  a["A"]')
        cleaned, tags = normalise_mermaid(src)
        assert cleaned
        assert not any("dangling_reference" in t for t in tags)


# ── Tier 6 — auto-repair (sink prune + leaf dedup) ────────────────────────

class TestSinkPrune:
    def test_six_edges_into_one_terminal_node_pruned(self):
        body_decls = "\n".join(f'  a{i}["action {i}"]' for i in range(6))
        body_edges = "\n".join(
            f"  q --> a{i}" for i in range(6)
        ) + "\n" + "\n".join(f"  a{i} --> end1" for i in range(6))
        src = (
            "flowchart TD\n"
            '  q{"check"} --> a0\n'
            + body_decls + "\n" + body_edges + '\n  end1["Issue Resolved"]'
        )
        cleaned, tags = normalise_mermaid(src)
        assert cleaned
        assert any(t.startswith("pruned_terminal_sink") for t in tags)
        # ``end1`` and all its inbound edges are gone.
        assert "end1" not in cleaned

    def test_under_threshold_sink_is_kept(self):
        # Only 3 edges into terminal — below the >=5 threshold, keep it.
        src = (
            "flowchart TD\n"
            "  q --> a\n  q --> b\n  q --> c\n"
            "  a --> done\n  b --> done\n  c --> done\n"
            '  a["A"]\n  b["B"]\n  c["C"]\n  done["Done"]\n  q{"q"}'
        )
        cleaned, tags = normalise_mermaid(src)
        assert cleaned
        assert not any("pruned_terminal_sink" in t for t in tags)
        assert "done" in cleaned


class TestLeafDedup:
    def test_identical_support_leaves_coalesce(self):
        src = (
            "flowchart TD\n"
            "  q --> a\n  q --> b\n  q --> c\n"
            '  a["a"]\n  b["b"]\n  c["c"]\n  q{"q"}\n'
            "  a --> support1\n  b --> support2\n  c --> support3\n"
            '  support1["Contact support 1-800-444-3353"]\n'
            '  support2["Contact support 1-800-444-3353"]\n'
            '  support3["Contact support 1-800-444-3353"]\n'
        )
        cleaned, tags = normalise_mermaid(src)
        assert cleaned
        assert any(t.startswith("deduped_leaves:") for t in tags)
        # Only one support node survives — count occurrences in declarations.
        assert cleaned.count("Contact support 1-800-444-3353") == 1

    def test_distinct_leaf_labels_are_not_deduped(self):
        src = (
            "flowchart TD\n"
            "  q --> a\n  q --> b\n"
            '  q{"q"}\n  a["First action"]\n  b["Second action"]'
        )
        cleaned, tags = normalise_mermaid(src)
        assert cleaned
        assert not any("deduped_leaves" in t for t in tags)

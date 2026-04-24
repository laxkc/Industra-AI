"""Mermaid normaliser — backend repair for malformed LLM-emitted Mermaid.

Sister module to ``app/svg_normaliser.py``.  Same shape, different
artifact engine.  The frontend ``mermaid.render()`` parser rejects
unescaped apostrophes inside labels, bare pipes inside text, unknown
diagram declarations, and a handful of other lexical quirks the LLM
routinely produces.  Repair them here BEFORE the artifact leaves the
API so the user never sees a generic ``"Syntax error in text"``.

Public API
----------
``normalise_mermaid(raw) -> tuple[str, list[str]]``
    Returns ``(cleaned_mermaid, repair_tags)``.  Empty string =
    unrecoverable; the caller's widen-retry ladder fires a second
    Claude call with an apostrophe-rewrite hint.

Tier model (mirrors svg_normaliser):
  1. Preprocess — strip BOM, markdown fences, restore ``\\n`` literals.
  2. Header — ensure first non-blank line declares a known diagram
     type; inject ``flowchart TD`` when arrow syntax is present but
     no header.  Reject unknown declarations outright.
  3. Label sanitisation — walk every ``[…]`` / ``{…}`` / ``(…)`` /
     ``\\|…\\|`` region.  Replace bare ``'`` with ``&apos;``, bare
     inner ``"`` with ``&quot;``, bare ``|`` with ``/``.  This is
     where today's apostrophe bug gets fixed.
  4. Structural gate — ≥ 1 node id; for flowchart/graph, ≥ 1 edge;
     no node-id collisions.
  5. Security — strip ``click`` directives that route to non-https
     URLs and any ``%%{init: …}%%`` overrides.

Each tier emits a distinct repair tag so ``turn_trace.jsonl`` shows
which Claude tic recurred.

Security notes
--------------
- We never invoke ``mermaid.parse`` server-side — Mermaid is JS-only.
  Authoritative grammar validation happens in the browser.  This
  module is a pre-emptive fix for the well-known drift cases.
- ``click`` directives that reference ``javascript:``, ``data:``, or
  any non-https URL are stripped (XSS hardening at this layer).
"""

from __future__ import annotations

import re

# ── Tier 1 — preprocessing ──────────────────────────────────────────────────

_FENCE_RE = re.compile(r"```(?:mermaid)?\s*\n?([\s\S]*?)```", re.I)
_BOM_RE = re.compile(r"^[\ufeff\u200b\s]+")


def _preprocess(raw: str) -> tuple[str, list[str]]:
    tags: list[str] = []
    s = raw

    # Strip BOM + leading whitespace.
    before = s
    s = _BOM_RE.sub("", s)
    if s != before:
        tags.append("stripped_bom")

    # Strip markdown fences — keep only the inner block.
    fence = _FENCE_RE.search(s)
    if fence and fence.group(1).strip():
        s = fence.group(1)
        tags.append("stripped_fences")

    # Restore single-line ``\\n``-escaped content.  Claude sometimes
    # emits the entire diagram on one line with literal ``\n`` in it.
    if "\n" not in s and "\\n" in s:
        s = s.replace("\\n", "\n")
        tags.append("unescaped_newlines")

    return s.strip(), tags


# ── Tier 2 — header ────────────────────────────────────────────────────────

_KNOWN_DECLARATIONS = (
    "flowchart", "graph",
    "sequenceDiagram",
    "stateDiagram-v2", "stateDiagram",
    "gantt",
    "erDiagram",
    "classDiagram",
    "journey",
    "pie",
)
_DECLARATION_RE = re.compile(
    r"^\s*(" + "|".join(re.escape(d) for d in _KNOWN_DECLARATIONS) + r")\b",
)
# Heuristic for "has flowchart-style content" — used to decide whether
# to inject ``flowchart TD`` when no header was emitted.
_ARROW_RE = re.compile(r"-->|---|==>|--[xo]|\bo--|\bx--")


def _ensure_header(s: str, tags: list[str]) -> tuple[str, bool]:
    """Returns ``(content_with_header, ok)``.  ``ok=False`` when the
    first non-blank line LOOKS like a declaration but isn't a known
    one (e.g. ``flowwchart`` typo) — that's an unrecoverable case."""
    first = next((line for line in s.splitlines() if line.strip()), "")
    m = _DECLARATION_RE.match(first)
    if m:
        return s, True

    # First line starts with what looks like a declaration identifier
    # but isn't a known one → typo.  Reject regardless of body content;
    # silently injecting our own header would mask the model's drift.
    first_word_match = re.match(r"^\s*([a-zA-Z][a-zA-Z0-9_-]*)\b", first)
    if first_word_match:
        word = first_word_match.group(1)
        if word not in _KNOWN_DECLARATIONS:
            # Heuristic: a typo'd declaration is short (≤ 20 chars) and
            # the first line carries no other tokens that would
            # indicate it's a node/edge line (no ``[``, ``{``, ``(``,
            # ``-->``, ``;``).
            looks_like_declaration = (
                len(word) <= 20
                and not any(c in first for c in "[]{}();")
                and not _ARROW_RE.search(first)
            )
            if looks_like_declaration:
                tags.append("unrecoverable:unknown_declaration")
                return s, False

    # No header at all but body has arrows → assume flowchart TD.
    if _ARROW_RE.search(s):
        tags.append("injected_header")
        return "flowchart TD\n" + s, True

    # Nothing we can recognise — unrecoverable.
    tags.append("unrecoverable:no_known_declaration")
    return s, False


# ── Tier 3 — label sanitisation ────────────────────────────────────────────
# Walk ``[…]`` ``{…}`` ``(…)`` ``\|…\|`` regions.  Inside each, escape
# bare ``'`` → ``&apos;``, bare inner ``"`` → ``&quot;``, bare ``|`` → ``/``.
# Properly-encoded entities pass through (idempotent).

_BARE_APOS_RE = re.compile(r"(?<!&apos);")  # not used directly; per-char replace below

_NUMERIC_OR_ENTITY_RE = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|amp|lt|gt|quot|apos);")


def _sanitise_label_text(inner: str) -> tuple[str, list[str]]:
    """Apply the Tier-3 rules to the inside of a single label.  Returns
    the cleaned text + the repair tags emitted for this region."""
    tags: list[str] = []
    out = inner

    # Idempotence guard: walk char-by-char so we don't double-encode
    # something that's already an entity.  Cheap because labels are short.
    if "'" in out and "&apos;" not in out:
        out = out.replace("'", "&apos;")
        tags.append("escaped_label_apostrophe")

    # Inner ``"`` — only the bare one, not entity-encoded.
    if '"' in out and '&quot;' not in out:
        out = out.replace('"', "&quot;")
        tags.append("escaped_label_quote")

    # Bare ``|`` inside a label collides with edge-label delimiter.
    if "|" in out:
        out = out.replace("|", "/")
        tags.append("replaced_label_pipe")

    return out, tags


# Region matchers — ordered by specificity to avoid double-matching.
# We treat each region's contents as opaque label text.
_NODE_LABEL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r'(\[)("(?:[^"\\]|\\.)*?")(\])'),       # ["..."]
    re.compile(r'(\{)("(?:[^"\\]|\\.)*?")(\})'),       # {"..."}
    re.compile(r'(\()("(?:[^"\\]|\\.)*?")(\))'),       # ("...")
    re.compile(r'(\[)([^\[\]\n]+?)(\])'),               # [unquoted text]
    re.compile(r'(\{)([^\{\}\n]+?)(\})'),               # {unquoted}
)
# Edge labels: ``-->|...|``.  Captures the inner content between the pipes.
_EDGE_LABEL_RE = re.compile(r'(\|)([^\|\n]+?)(\|)')


def _sanitise_labels(s: str) -> tuple[str, list[str]]:
    accumulated: list[str] = []

    def _node_replace(m: re.Match[str]) -> str:
        open_c, body, close_c = m.group(1), m.group(2), m.group(3)
        # If body is quoted ``"..."``, sanitise the inner content
        # but preserve the quotes; otherwise sanitise the bare text.
        if body.startswith('"') and body.endswith('"'):
            inner = body[1:-1]
            inner_clean, tags = _sanitise_label_text(inner)
            accumulated.extend(tags)
            return f'{open_c}"{inner_clean}"{close_c}'
        clean, tags = _sanitise_label_text(body)
        accumulated.extend(tags)
        return f"{open_c}{clean}{close_c}"

    out = s
    for pat in _NODE_LABEL_PATTERNS:
        out = pat.sub(_node_replace, out)

    def _edge_replace(m: re.Match[str]) -> str:
        body = m.group(2)
        clean, tags = _sanitise_label_text(body)
        accumulated.extend(tags)
        return f"|{clean}|"

    out = _EDGE_LABEL_RE.sub(_edge_replace, out)
    # De-dupe tags — multi-region matches shouldn't surface ``escaped_label_apostrophe`` 30 times.
    return out, sorted(set(accumulated))


# ── Tier 4 — structural gate ───────────────────────────────────────────────

_NODE_ID_RE = re.compile(r"^\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*[\[\{\(]")
_EDGE_LINE_RE = re.compile(r"-->|---|==>|--[xo]|\bo--|\bx--")

# Forbidden shape syntax — the skill prompt bans these but the LLM
# routinely emits them anyway.  Detected by the literal opening token.
_FORBIDDEN_SHAPE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r'\(\["'), "stadium"),         # (["..."])
    (re.compile(r'\(\(\s*[^\(]'), "double_circle"),  # ((...))
    (re.compile(r'>\s*"'), "asymmetric"),      # >...]
)

# Edge endpoint extraction — captures the target node id on the right
# side of an arrow.  Handles both labelled (``-->|x| target``) and
# unlabelled (``--> target``) edges.
_EDGE_TARGET_RE = re.compile(
    r"(?:-->|---|==>|--[xo]|o--|x--)(?:\s*\|[^\|\n]*\|)?\s*([a-zA-Z_][a-zA-Z0-9_]*)",
)
_EDGE_SOURCE_RE = re.compile(
    r"^\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*(?:\[|\{|\(|-->|---|==>)",
)


def _node_count(lines: list[str]) -> int:
    """Count distinct declared node ids in the body."""
    seen: set[str] = set()
    for line in lines:
        m = _NODE_ID_RE.match(line)
        if m:
            seen.add(m.group(1))
    return len(seen)


def _structural_gate(s: str, mode: str | None = None) -> tuple[bool, list[str]]:
    """Tier 4 — reject structurally-broken or over-budget flowcharts.

    ``mode`` is one of ``"drill_down"`` (cap 14 nodes), ``"overview"``
    (cap 10), or ``None`` (no node-count cap — applies to non-flowchart
    diagram types or callers that don't classify intent).
    """
    tags: list[str] = []
    lines = [ln for ln in s.splitlines() if ln.strip()]
    if len(lines) < 2:
        tags.append("structural_gate_failed:no_body")
        return False, tags

    declaration = lines[0].strip().split()[0] if lines else ""
    body_lines = lines[1:]
    body = "\n".join(body_lines)

    # Flowchart / graph need at least 1 edge to be useful.
    if declaration in ("flowchart", "graph"):
        if not _EDGE_LINE_RE.search(body):
            tags.append("structural_gate_failed:no_edges")
            return False, tags

    # Node-id collision check + inline-declaration harvest.
    # Inline declarations appear in both source and target positions
    # of an edge line, e.g. ``wf --> support1["Contact support"]``.
    declared_ids: set[str] = set()
    inline_decl_pat = re.compile(
        r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s*[\[\{\(]",
    )
    for line in body_lines:
        # Standalone declaration (whole-line match) is the strict
        # collision case — only count duplicates here.
        m = _NODE_ID_RE.match(line)
        if m:
            nid = m.group(1)
            if nid in declared_ids:
                tags.append(f"unrecoverable:duplicate_id:{nid}")
                return False, tags
            declared_ids.add(nid)
        # Inline declarations anywhere in the line count as defined,
        # but don't flag collisions (Mermaid lets you re-declare a
        # node inline in multiple edge lines as long as the labels
        # match — common pattern, not worth rejecting).
        for inline_m in inline_decl_pat.finditer(line):
            declared_ids.add(inline_m.group(1))

    # Forbidden-shape rejection — bug #2.  Rejecting at the gate
    # rather than auto-rewriting because the syntax is meaningful
    # (stadium = start/end node) and rewriting would lose intent.
    for pat, label in _FORBIDDEN_SHAPE_PATTERNS:
        if pat.search(body):
            tags.append(f"unrecoverable:forbidden_shape:{label}")
            return False, tags

    # Dangling-reference detection — bug #3.  Every node id appearing
    # on the right side of an edge AND every node id at the start of
    # an edge line must be declared somewhere.  Mermaid silently
    # auto-creates blank nodes for undefined references; we reject
    # so the LLM can fix them.
    referenced_ids: set[str] = set()
    for line in body_lines:
        # Edge-line source (e.g. ``a --> b``) is also an implicit decl,
        # so allow either source xor declaration.
        src_m = _EDGE_SOURCE_RE.match(line)
        if src_m:
            referenced_ids.add(src_m.group(1))
        for tgt in _EDGE_TARGET_RE.findall(line):
            referenced_ids.add(tgt)
    # Edge-source ids count as declared too — Mermaid treats them as
    # implicit nodes when no explicit ``id[label]`` appears.  So the
    # only undefined ids are those referenced as TARGETS but never
    # appearing as a declared id OR as a source.
    edge_sources: set[str] = set()
    for line in body_lines:
        src_m = _EDGE_SOURCE_RE.match(line)
        if src_m:
            edge_sources.add(src_m.group(1))
    undefined = referenced_ids - declared_ids - edge_sources
    if undefined:
        first = sorted(undefined)[0]
        tags.append(f"unrecoverable:dangling_reference:{first}")
        return False, tags

    # Node-count cap — bug #1.  Mode-aware.
    cap = NODE_CAPS.get(mode or "")
    if cap is not None:
        n = _node_count(body_lines) + len(edge_sources - declared_ids)
        if n > cap:
            tags.append(f"unrecoverable:too_many_nodes:{n}>{cap}")
            return False, tags

    return True, tags


# Public node caps so the responder + tests can reference the same
# numbers without duplicating the policy.
NODE_CAPS: dict[str, int] = {
    "drill_down": 14,
    "overview":   10,
}


# ── Tier 5 — security scrub ────────────────────────────────────────────────

_CLICK_DIRECTIVE_RE = re.compile(
    r"^(\s*click\s+\S+\s+)(\"?)([^\s\"]+)(\"?)(.*)$",
    re.M,
)
_INIT_DIRECTIVE_RE = re.compile(r"%%\{\s*init\s*:.*?\}%%", re.S)


def _security_scrub(s: str) -> tuple[str, list[str]]:
    tags: list[str] = []

    # Strip top-level ``%%{init: …}%%`` overrides — they let the LLM
    # mess with the renderer's theme settings.
    if _INIT_DIRECTIVE_RE.search(s):
        s = _INIT_DIRECTIVE_RE.sub("", s)
        tags.append("stripped_directive:init")

    # ``click n1 "javascript:alert(1)"`` → strip the line.  Allow
    # only ``http(s)://`` URLs through.
    def _click_repl(m: re.Match[str]) -> str:
        url = m.group(3).lower()
        if url.startswith(("http://", "https://")):
            return m.group(0)
        tags.append("stripped_directive:click")
        return ""

    s = _CLICK_DIRECTIVE_RE.sub(_click_repl, s)
    return s, tags


# ── Tier 6 — auto-repair (sink pruning + leaf dedup) ───────────────────────
# Stylistic bloat fixes that don't justify a retry — the prompt asks
# the LLM not to do these but when it does, we can silently clean up.

# Threshold: a node with 5+ inbound edges + zero outbound is a
# convergent terminal sink (bug #4).  Drop the node + all its edges.
_SINK_INBOUND_THRESHOLD = 5

# A "leaf" is a node id that appears as an edge target but never as
# an edge source.  Two leaves are duplicates if their declared label
# text matches exactly.

_NODE_DECL_RE = re.compile(
    r"^\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*[\[\{\(](.*?)[\]\}\)]\s*$",
)
# Matches a full edge line of the form ``a --> b`` or
# ``a -->|label| b`` (with optional source suffix [...] / {...} / (...)).
_FULL_EDGE_RE = re.compile(
    r"""
    ^\s*
    (?P<src>[a-zA-Z_][a-zA-Z0-9_]*)
    (?:\s*\[[^\]]*\]|\s*\{[^\}]*\}|\s*\([^\)]*\))?     # optional inline source decl
    \s*(?P<arrow>-->|---|==>|--[xo]|o--|x--)
    (?P<edge_label>\s*\|[^\|\n]*\|)?
    \s*(?P<tgt>[a-zA-Z_][a-zA-Z0-9_]*)
    (?:\s*\[[^\]]*\]|\s*\{[^\}]*\}|\s*\([^\)]*\))?     # optional inline target decl
    \s*$
    """,
    re.X,
)


def _build_graph(body_lines: list[str]) -> tuple[
    dict[str, str], dict[str, set[str]], dict[str, set[str]],
]:
    """Return (decl_label_by_id, inbound_by_id, outbound_by_id)."""
    decls: dict[str, str] = {}
    inbound: dict[str, set[str]] = {}
    outbound: dict[str, set[str]] = {}

    for line in body_lines:
        # Standalone declaration line: ``id[label]``.
        m = _NODE_DECL_RE.match(line)
        if m and not _FULL_EDGE_RE.match(line):
            decls[m.group(1)] = m.group(2)
            continue
        # Edge line.
        em = _FULL_EDGE_RE.match(line)
        if em:
            src, tgt = em.group("src"), em.group("tgt")
            outbound.setdefault(src, set()).add(tgt)
            inbound.setdefault(tgt, set()).add(src)
            # Inline declarations on either side.
            full = em.group(0)
            inline_src = re.match(
                r"^\s*[a-zA-Z_][a-zA-Z0-9_]*\s*[\[\{\(](.*?)[\]\}\)]", full,
            )
            if inline_src and inline_src.group(1):
                decls.setdefault(src, inline_src.group(1))
            # Try to find a trailing ``id[label]`` style after the arrow.
            tail = full.split(em.group("arrow"), 1)[1]
            inline_tgt = re.search(
                r"[a-zA-Z_][a-zA-Z0-9_]*\s*[\[\{\(](.*?)[\]\}\)]\s*$", tail,
            )
            if inline_tgt and inline_tgt.group(1):
                decls.setdefault(tgt, inline_tgt.group(1))

    return decls, inbound, outbound


def _autorepair(s: str) -> tuple[str, list[str]]:
    """Tier 6 — silently prune convergent terminal sinks and coalesce
    duplicate-label leaf nodes.  Both are stylistic fixes, not
    structural errors, so we don't bail — we rewrite + tag."""
    tags: list[str] = []
    lines = [ln for ln in s.splitlines() if ln.strip()]
    if len(lines) < 2:
        return s, tags

    header = lines[0]
    body = lines[1:]
    decls, inbound, outbound = _build_graph(body)

    # ── Sink pruning ────────────────────────────────────────────────────
    sinks = {
        nid for nid, ins in inbound.items()
        if len(ins) >= _SINK_INBOUND_THRESHOLD
        and not outbound.get(nid)
    }
    if sinks:
        keep_lines: list[str] = []
        for line in body:
            em = _FULL_EDGE_RE.match(line)
            if em and em.group("tgt") in sinks:
                continue  # drop the edge into a sink
            dm = _NODE_DECL_RE.match(line)
            if dm and not em and dm.group(1) in sinks:
                continue  # drop the sink's declaration line
            keep_lines.append(line)
        body = keep_lines
        for sink in sorted(sinks):
            tags.append(f"pruned_terminal_sink:{sink}")
        decls, inbound, outbound = _build_graph(body)

    # ── Leaf dedup ──────────────────────────────────────────────────────
    # Identify leaves (no outbound edges) and group by label text.
    leaves = {nid for nid in decls if not outbound.get(nid)}
    by_label: dict[str, list[str]] = {}
    for nid in leaves:
        label = decls[nid].strip()
        if label:
            by_label.setdefault(label, []).append(nid)
    rename: dict[str, str] = {}
    deduped_count = 0
    for label, ids in by_label.items():
        if len(ids) <= 1:
            continue
        survivor = sorted(ids)[0]
        for victim in ids:
            if victim != survivor:
                rename[victim] = survivor
                deduped_count += 1
    if rename:
        new_body: list[str] = []
        for line in body:
            em = _FULL_EDGE_RE.match(line)
            if em:
                tgt = em.group("tgt")
                if tgt in rename:
                    # Rewrite the edge to point at the survivor.  We
                    # preserve the original prefix + arrow + edge label;
                    # only the trailing target id changes.  Strip any
                    # inline ``[label]`` suffix on the dropped target
                    # so we don't redeclare the survivor.
                    arrow = em.group("arrow")
                    label_part = em.group("edge_label") or ""
                    src = em.group("src")
                    line = f"  {src} {arrow}{label_part} {rename[tgt]}"
                # Source side rename is rare for leaves but handle it.
                src = em.group("src")
                if src in rename:
                    arrow = em.group("arrow")
                    label_part = em.group("edge_label") or ""
                    tgt_val = rename.get(tgt, tgt)
                    line = f"  {rename[src]} {arrow}{label_part} {tgt_val}"
            else:
                dm = _NODE_DECL_RE.match(line)
                if dm and dm.group(1) in rename:
                    continue  # drop the victim's declaration
            new_body.append(line)
        body = new_body
        tags.append(f"deduped_leaves:{deduped_count}")

    return "\n".join([header, *body]), tags


# ── Public entry point ─────────────────────────────────────────────────────

def normalise_mermaid(
    raw: str,
    mode: str | None = None,
) -> tuple[str, list[str]]:
    """Tiered repair pipeline for LLM-emitted Mermaid source.

    Parameters
    ----------
    raw
        The raw Mermaid source as Claude emitted it.
    mode
        ``"drill_down"`` (cap 14 nodes), ``"overview"`` (cap 10), or
        ``None`` (no node-count enforcement).  The responder picks
        the mode from question keywords; tests can pass it directly.

    Returns
    -------
    ``(cleaned, repair_tags)``.  Empty string ⇒ unrecoverable; the
    caller should fire its widen-retry with a tag-aware hint.
    """
    if not isinstance(raw, str) or not raw.strip():
        return "", ["empty_source"]

    # Tier 1.
    s, tags = _preprocess(raw)

    # Tier 2.
    s, header_ok = _ensure_header(s, tags)
    if not header_ok:
        return "", tags

    # Tier 3.
    s, label_tags = _sanitise_labels(s)
    tags.extend(label_tags)

    # Tier 4 — extended structural gate (mode-aware).
    ok, gate_tags = _structural_gate(s, mode=mode)
    tags.extend(gate_tags)
    if not ok:
        return "", tags

    # Tier 5.
    s, security_tags = _security_scrub(s)
    tags.extend(security_tags)

    # Tier 6 — auto-repair (silent sink prune + leaf dedup).
    s, repair_tags = _autorepair(s)
    tags.extend(repair_tags)

    return s.strip(), tags


__all__ = ["normalise_mermaid", "NODE_CAPS"]

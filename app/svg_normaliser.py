"""SVG normaliser — backend repair for malformed LLM-emitted SVG.

Claude Haiku emits SVG as a plain string produced by an HTML-lenient
mental model.  Bare ``&`` in text nodes (``HOUSING & STRUCTURE``),
unescaped ``<`` in descriptions (``voltage < 240V``), unclosed tags,
mismatched quotes, markdown fences around the source, and named HTML
entities (``&nbsp;``) all flow through.  The frontend's strict
``image/svg+xml`` parser then rejects the whole document and the user
sees a tombstone.

This module repairs those malformations on the backend BEFORE the SVG
leaves the API.  Strict XML becomes the contract; the LLM retries on
genuine structural failures, not on formatting slips the parser can
fix.  The frontend allow-list scrub still runs — defence in depth.

Public API
----------
``normalise_svg(raw) -> tuple[str, list[str]]``
    Returns ``(cleaned_svg, repair_tags)``.  An empty string means the
    input was unrecoverable; the caller's widen-retry ladder should
    fire a second Claude call with an XML-escape hint.

Tiered repair pipeline
----------------------
1. Preprocess — strip markdown fences, BOM, leading/trailing prose,
   escape bare ``&``, rewrite named HTML entities to numeric refs.
2. Strict XML parse — stdlib ``xml.etree.ElementTree``.
3. HTML-lenient fallback — stdlib ``html.parser`` with attribute-case
   canonicalisation (SVG is case-sensitive for ``viewBox``,
   ``preserveAspectRatio``, ``refX`` etc.; HTML parsing lowercases
   everything).
4. Structural gate — bounded viewBox + >=2 primitives + >=1 text label.
5. Allow-list scrub — same tags + attrs policy as the frontend.

Each tier emits a distinct repair tag so ``turn_trace.jsonl`` can
show which Claude tics recur.  The security boundary (allow-list)
runs regardless of which tier parsed the document.

Security notes
--------------
- Stdlib ``xml.etree.ElementTree`` in Python 3.13 disables external
  entity resolution by default; no XXE vector.
- Stdlib ``html.parser`` does no DTD or entity resolution; safe.
- The allow-list scrub strips ``<script>``, ``<foreignObject>``,
  ``on*`` attributes, and ``href="javascript:..."`` regardless of the
  parse tier that produced the tree.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

# Register SVG namespace with a blank prefix so ``ET.tostring`` emits
# elements without an ``ns0:`` prefix.  Module-level side effect — safe
# because the mapping is global and idempotent.
ET.register_namespace("", "http://www.w3.org/2000/svg")


# ── Tier 1 — preprocessing helpers ──────────────────────────────────────────

# Named HTML entities that XML strict-mode rejects.  Rewritten to
# numeric references (which ARE valid XML).  Keep this list tight —
# the goal is "fix Claude's common tics", not "build an HTML entity
# resolver".  Unknown named entities get the bare-& treatment (escaped
# to ``&amp;name;`` literal text).
_HTML_ENTITIES: dict[str, int] = {
    "nbsp": 160, "copy": 169, "reg": 174, "trade": 8482,
    "ndash": 8211, "mdash": 8212, "hellip": 8230,
    "larr": 8592, "rarr": 8594, "uarr": 8593, "darr": 8595,
    "laquo": 171, "raquo": 187, "times": 215, "divide": 247,
    "deg": 176, "plusmn": 177, "micro": 181,
}

_FENCE_RE = re.compile(r"```(?:svg|xml)?\s*([\s\S]*?)```", re.I)
_SVG_BLOCK_SLICE_RE = re.compile(r"<svg\b[\s\S]*?</svg>", re.I)
_NUMERIC_ENTITY_RE = re.compile(r"&#(?:\d+|x[0-9a-fA-F]+);")
_NAMED_ENTITY_RE = re.compile(r"&([a-zA-Z][a-zA-Z0-9]{0,31});")
_BARE_AMP_RE = re.compile(
    r"&(?!(?:#\d+|#x[0-9a-fA-F]+|amp|lt|gt|quot|apos);)",
)


def _preprocess(raw: str) -> tuple[str, list[str]]:
    """Apply cheap string-level fixes before any XML parse attempt."""
    tags: list[str] = []
    s = raw

    # Strip BOM + leading whitespace.
    if s.startswith("\ufeff"):
        s = s.lstrip("\ufeff")
        tags.append("stripped_bom")

    # Strip markdown fences — keep only the fenced inner block.
    fence_match = _FENCE_RE.search(s)
    if fence_match and "<svg" in fence_match.group(1).lower():
        s = fence_match.group(1)
        tags.append("stripped_fences")

    # Strip surrounding prose — if a bare ``<svg>…</svg>`` block exists
    # inside longer text, keep only the block.
    if "<svg" in s.lower() and not s.lstrip().lower().startswith("<svg"):
        block = _SVG_BLOCK_SLICE_RE.search(s)
        if block:
            s = block.group(0)
            tags.append("stripped_prose")

    # Rewrite named HTML entities → numeric.  Unknown names fall
    # through to the bare-& escape below (turning into literal
    # ``&amp;foo;`` visible text — loud but not broken).
    def _named_sub(m: re.Match[str]) -> str:
        name = m.group(1)
        code = _HTML_ENTITIES.get(name.lower())
        if code is None:
            return m.group(0)
        return f"&#{code};"

    before = s
    s = _NAMED_ENTITY_RE.sub(
        lambda m: _named_sub(m) if m.group(1).lower() not in (
            "amp", "lt", "gt", "quot", "apos",
        ) else m.group(0),
        s,
    )
    if s != before:
        tags.append("rewrote_html_entity")

    # Escape bare ``&`` — idempotent via negative lookahead for known
    # entities (including the numeric refs we just emitted).
    before = s
    s = _BARE_AMP_RE.sub("&amp;", s)
    if s != before:
        tags.append("escaped_bare_ampersand")

    return s, tags


# ── Tier 3 — HTML-lenient fallback parser ──────────────────────────────────

# Attribute-case map: HTML parsing lowercases everything, but SVG is
# case-sensitive for a handful of camelCase attributes.  Rewrite these
# back to canonical casing after the lenient parse.  Pinned list — any
# SVG attr not here stays lowercase (which is valid SVG for most).
_ATTR_CASE_MAP: dict[str, str] = {
    "viewbox": "viewBox",
    "preserveaspectratio": "preserveAspectRatio",
    "refx": "refX",
    "refy": "refY",
    "markerwidth": "markerWidth",
    "markerheight": "markerHeight",
    "markerunits": "markerUnits",
    "gradientunits": "gradientUnits",
    "gradienttransform": "gradientTransform",
    "patternunits": "patternUnits",
    "patterntransform": "patternTransform",
    "clippathunits": "clipPathUnits",
    "maskunits": "maskUnits",
    "maskcontentunits": "maskContentUnits",
    "spreadmethod": "spreadMethod",
    "textlength": "textLength",
    "lengthadjust": "lengthAdjust",
}

# Tags that never have a closing pair in SVG primitive usage — always
# emit as self-closing during reserialisation.
_SELF_CLOSING_TAGS = frozenset({
    "rect", "circle", "ellipse", "line", "polyline", "polygon",
    "path", "use", "image", "stop",
})


class _LenientSvgParser(HTMLParser):
    """Parse malformed SVG via stdlib ``html.parser``.

    ``html.parser`` accepts bare ``<``/``>``, unclosed tags, duplicate
    attributes, mismatched quotes, and HTML entity soup without
    raising — exactly the failure modes strict XML rejects.  We build
    a minimal tree and reserialise as well-formed XML.

    Only captures the first ``<svg>`` subtree encountered; stray
    sibling elements (prose, extra roots) are dropped.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root: _Node | None = None
        self._stack: list[_Node] = []
        self._capturing: bool = False

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]],
    ) -> None:
        if tag == "svg" and self.root is None:
            node = _Node(tag, _canon_attrs(attrs))
            self.root = node
            self._stack.append(node)
            self._capturing = True
            return
        if not self._capturing or not self._stack:
            return
        node = _Node(tag, _canon_attrs(attrs))
        self._stack[-1].children.append(node)
        # Void-like primitives: push so text gets attached, pop on endtag.
        self._stack.append(node)

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]],
    ) -> None:
        # Self-closing tag: no push/pop.
        if not self._capturing or not self._stack:
            if tag == "svg" and self.root is None:
                node = _Node(tag, _canon_attrs(attrs))
                self.root = node
            return
        node = _Node(tag, _canon_attrs(attrs))
        self._stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        if not self._capturing or not self._stack:
            return
        # Pop until we find a matching tag (tolerate unclosed siblings).
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i].tag == tag:
                del self._stack[i:]
                break
        if tag == "svg":
            self._capturing = False

    def handle_data(self, data: str) -> None:
        if not self._capturing or not self._stack:
            return
        if not data:
            return
        self._stack[-1].text_parts.append(data)


class _Node:
    """Minimal DOM node for the lenient parser's output."""

    __slots__ = ("tag", "attrs", "children", "text_parts")

    def __init__(self, tag: str, attrs: dict[str, str]) -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: list[_Node] = []
        self.text_parts: list[str] = []


def _canon_attrs(raw: list[tuple[str, str | None]]) -> dict[str, str]:
    """Canonicalise attribute case + drop Nones.

    ``html.parser`` gives us lowercased attribute names; rewrite SVG
    camelCase attrs back via the pinned map.  Drop attributes whose
    value is None (boolean-style HTML attrs — not valid in SVG).
    """
    out: dict[str, str] = {}
    for name, value in raw:
        if value is None:
            continue
        canonical = _ATTR_CASE_MAP.get(name.lower(), name.lower())
        out[canonical] = value
    return out


def _serialise(node: _Node) -> str:
    """Serialise a ``_Node`` tree to well-formed XML."""
    attrs = "".join(
        f' {k}="{_escape_attr(v)}"' for k, v in node.attrs.items()
    )
    children_xml = "".join(_serialise(c) for c in node.children)
    text_xml = _escape_text("".join(node.text_parts))

    if not children_xml and not text_xml:
        if node.tag in _SELF_CLOSING_TAGS:
            return f"<{node.tag}{attrs}/>"
        return f"<{node.tag}{attrs}></{node.tag}>"
    return f"<{node.tag}{attrs}>{text_xml}{children_xml}</{node.tag}>"


def _escape_attr(v: str) -> str:
    return (v.replace("&", "&amp;")
             .replace('"', "&quot;")
             .replace("<", "&lt;")
             .replace(">", "&gt;"))


def _escape_text(v: str) -> str:
    return (v.replace("&", "&amp;")
             .replace("<", "&lt;")
             .replace(">", "&gt;"))


def _html_fallback_parse(source: str) -> tuple[str | None, list[str]]:
    """Run Tier 3 — lenient parse + SVG attr-case canonicalisation +
    reserialise.  Returns ``(xml_string, tags)`` or ``(None, tags)``
    when no ``<svg>`` root was found."""
    parser = _LenientSvgParser()
    try:
        parser.feed(source)
        parser.close()
    except Exception:
        return None, ["html_fallback_failed"]
    if parser.root is None:
        return None, ["no_svg_root_in_html_fallback"]
    # Force xmlns onto the root so the serialised output is a
    # standalone SVG document (frontend parser expects this).
    if "xmlns" not in parser.root.attrs:
        parser.root.attrs["xmlns"] = "http://www.w3.org/2000/svg"
    return _serialise(parser.root), ["html_fallback_used"]


# ── Tier 4 — structural gate ────────────────────────────────────────────────

_ALLOWED_PRIMITIVES = frozenset({
    "rect", "circle", "ellipse", "line", "polyline", "polygon", "path",
})


def _structural_gate(root: ET.Element) -> tuple[bool, list[str]]:
    """Return ``(ok, violation_tags)``.  Same contract as the
    frontend's viewBox gate: bounded viewBox, >=2 primitives,
    >=1 text label."""
    tags: list[str] = []

    viewbox = root.get("viewBox")
    if not viewbox:
        tags.append("structural_gate_failed:missing_viewbox")
        return False, tags
    parts = viewbox.strip().split()
    try:
        if len(parts) != 4:
            raise ValueError
        _x, _y, w, h = (float(p) for p in parts)
        if w <= 0 or h <= 0:
            tags.append("structural_gate_failed:unbounded_viewbox")
            return False, tags
    except ValueError:
        tags.append("structural_gate_failed:malformed_viewbox")
        return False, tags

    primitives = 0
    texts = 0
    for el in root.iter():
        local = el.tag.rsplit("}", 1)[-1]
        if local in _ALLOWED_PRIMITIVES:
            primitives += 1
        elif local == "text":
            texts += 1
    if primitives < 2:
        tags.append("structural_gate_failed:insufficient_primitives")
        return False, tags
    if texts < 1:
        tags.append("structural_gate_failed:no_text_label")
        return False, tags
    return True, tags


# ── Tier 5 — allow-list scrub ──────────────────────────────────────────────

_ALLOWED_TAGS = frozenset({
    "svg", "g", "defs", "marker", "title", "desc",
    "rect", "circle", "ellipse", "line", "polyline", "polygon", "path",
    "text", "tspan", "style",
})

# Any attribute not in this set is dropped.  Matches the frontend
# allow-list in ``web/lib/sanitize-svg.ts`` so both sides agree.
_ALLOWED_ATTRS = frozenset({
    "id", "class", "viewBox", "width", "height",
    "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry",
    "d", "points", "transform",
    "fill", "stroke", "stroke-width", "stroke-linecap",
    "stroke-linejoin", "stroke-dasharray",
    "opacity", "fill-opacity", "stroke-opacity",
    "font-family", "font-size", "font-weight",
    "text-anchor", "dominant-baseline",
    "xmlns", "preserveAspectRatio",
    "marker-end", "marker-start", "marker-mid",
    "orient", "refX", "refY",
    "markerWidth", "markerHeight", "markerUnits",
})


def _scrub(root: ET.Element, tags: list[str]) -> None:
    """Walk the tree; strip disallowed tags + attributes in place."""
    # Collect children to drop, then remove (mutating while iterating
    # ElementTree doesn't work).
    for parent in list(root.iter()):
        doomed: list[ET.Element] = []
        for child in list(parent):
            local = child.tag.rsplit("}", 1)[-1]
            if local not in _ALLOWED_TAGS:
                tags.append(f"stripped_tag:{local}")
                doomed.append(child)
        for d in doomed:
            parent.remove(d)

        # Attribute scrub — attr names can be namespaced; strip namespace
        # and lowercase for the ``on*`` / ``href`` / ``src`` checks.
        for name in list(parent.attrib.keys()):
            local = name.rsplit("}", 1)[-1]
            lo = local.lower()
            if lo.startswith("on"):
                tags.append(f"stripped_attr:{parent.tag}:{local}")
                del parent.attrib[name]
                continue
            if lo in ("href", "xlink:href", "src"):
                tags.append(f"stripped_external_ref:{parent.tag}:{local}")
                del parent.attrib[name]
                continue
            if local not in _ALLOWED_ATTRS:
                tags.append(f"stripped_attr:{parent.tag}:{local}")
                del parent.attrib[name]


# ── Public entry point ─────────────────────────────────────────────────────

def normalise_svg(raw: str) -> tuple[str, list[str]]:
    """Tiered repair pipeline.  Returns ``(cleaned_svg, repair_tags)``.

    Empty-string result means the input was unrecoverable; the caller
    should trigger its widen-retry ladder with an XML-escape hint in
    the next Claude user message.
    """
    if not isinstance(raw, str) or not raw.strip():
        return "", ["empty_source"]

    # Tier 1.
    prepared, tags = _preprocess(raw)

    # Tier 2 — strict XML parse.
    root: ET.Element | None = None
    try:
        root = ET.fromstring(prepared)
    except ET.ParseError:
        root = None

    # Tier 3 — HTML-lenient fallback when strict parse fails.
    if root is None:
        fallback_xml, fallback_tags = _html_fallback_parse(prepared)
        tags.extend(fallback_tags)
        if fallback_xml is None:
            tags.append("unrecoverable")
            return "", tags
        try:
            root = ET.fromstring(fallback_xml)
        except ET.ParseError:
            tags.append("unrecoverable")
            return "", tags

    # Guard: we only accept a ``<svg>`` root.  Anything else (a stray
    # ``<html>`` from the lenient parser, a ``<div>`` wrapper) is
    # unrecoverable.
    local_root = root.tag.rsplit("}", 1)[-1]
    if local_root != "svg":
        tags.append("unrecoverable:non_svg_root")
        return "", tags

    # Tier 4 — structural gate.
    ok, gate_tags = _structural_gate(root)
    tags.extend(gate_tags)
    if not ok:
        return "", tags

    # Tier 5 — allow-list scrub.
    _scrub(root, tags)

    # Re-run the structural gate post-scrub in case the scrub stripped
    # primitives below the threshold (e.g. the SVG was mostly
    # ``<foreignObject>``).
    ok, gate_tags = _structural_gate(root)
    if not ok:
        tags.extend(f"post_scrub_{t}" for t in gate_tags)
        return "", tags

    try:
        # Module-level ``register_namespace("", svg_ns)`` keeps the
        # output free of ``ns0:`` prefixes.
        cleaned = ET.tostring(root, encoding="unicode")
    except Exception:
        tags.append("serialize_failed")
        return "", tags

    return cleaned, tags


__all__ = ["normalise_svg"]

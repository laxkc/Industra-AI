"""
Curator audit — reports where the deterministic data layer is thin or
potentially stale relative to the ingested document corpus.

This is the "human-review gate" from the refactor plan §6.5: you run it
periodically against a live ingested document, it emits a report, and
you decide whether to promote new rows into ``data/*.json``.  It does
NOT auto-write.

What it checks
--------------
1. **Eval coverage** — walks the labeled eval dataset and, for each
   question tagged "numeric", "safety", or "troubleshooting", verifies
   that the router dispatches a rule AND that the dispatched tool
   returns a HIT.  Reports the Qs that fall through.
2. **Page-level gaps** — for every structured page JSON that mentions
   known numeric tokens (amperage, SCFH, duty cycle, polarity words),
   verifies that at least one data file already cites that page.
3. **Version drift** — reports each data/*.json's ``_meta.version`` so
   the reviewer can sanity-check the last update date.

Usage
-----
    python -m tools.seed_data_audit --doc-dir app/storage/documents/<uuid>

The script has zero network / DB dependency.  It reads the bundled eval
set and per-page JSON files on disk.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

# Set up import path so this runs as ``python -m tools.seed_data_audit`` from repo root.
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from app.services import data_layer_router as rtr  # noqa: E402
from app.tools._data_store import FILES as DATA_FILES, load, version_of  # noqa: E402


# ── Eval-coverage audit ─────────────────────────────────────────────────────

_NUMERIC_KWS = (
    "voltage", "amperage", "amps", "wire speed", "wfs", "duty cycle",
    "polarity", "dcep", "dcen", "setting", "setup for", "for mig",
    "for tig", "for stick", "wire size", "gas flow", "cfh", "scfh",
    "tension", "feed", "current range",
)
_SAFETY_KWS = (
    "warning", "safety", "hazard", "danger", "ppe", "precaution",
    "shock", "fume", "burn", "combustible", "extinguisher",
    "shade", "ventilation", "pacemaker", "outdoor", "grounding",
)
_TROUBLE_KWS = (
    "not feeding", "not welding", "wont", "won't", "trouble",
    "porosity", "spatter", "bird nest", "bird's nest", "birdnest",
    "issue", "problem", "fix", "overheat", "weak arc",
)


def _categorise(question: str) -> str:
    ql = question.lower()
    if any(k in ql for k in _NUMERIC_KWS):
        return "numeric"
    if any(k in ql for k in _TROUBLE_KWS):
        return "troubleshooting"
    if any(k in ql for k in _SAFETY_KWS):
        return "safety"
    return "other"


def audit_eval_coverage(eval_path: Path) -> dict:
    """Report which data-layer-sensitive eval questions still route to nothing."""
    raw = json.loads(eval_path.read_text(encoding="utf-8"))
    questions = raw.get("questions") or raw.get("items") or []

    summary = {
        "total":         len(questions),
        "by_category":   defaultdict(lambda: {"total": 0, "routed": 0, "hits": 0}),
        "unrouted_ids":  [],
        "routed_but_miss_ids": [],
    }

    for q in questions:
        cat = _categorise(q.get("question", ""))
        if cat == "other":
            continue
        b = summary["by_category"][cat]
        b["total"] += 1
        block = rtr.route(q["question"])
        if block is None:
            summary["unrouted_ids"].append({"id": q["id"], "category": cat, "question": q["question"]})
            continue
        b["routed"] += 1
        if block.has_hits():
            b["hits"] += 1
        else:
            summary["routed_but_miss_ids"].append({
                "id": q["id"], "category": cat, "intent": block.intent,
                "question": q["question"],
            })

    summary["by_category"] = {k: dict(v) for k, v in summary["by_category"].items()}
    return summary


# ── Page-level audit ─────────────────────────────────────────────────────────

_AMPS_RE = re.compile(r"\b\d{2,3}\s*a(?:mps|mperage)?\b", re.I)
_SCFH_RE = re.compile(r"\b(?:scfh|cfh|gas flow)\b", re.I)
_DUTY_RE = re.compile(r"\bduty cycle\b", re.I)
_POLAR_RE = re.compile(r"\b(dcep|dcen|polarity|electrode (positive|negative))\b", re.I)


def _page_signals(text: str) -> set[str]:
    sigs: set[str] = set()
    if _AMPS_RE.search(text): sigs.add("amps")
    if _SCFH_RE.search(text): sigs.add("scfh")
    if _DUTY_RE.search(text): sigs.add("duty_cycle")
    if _POLAR_RE.search(text): sigs.add("polarity")
    return sigs


def _data_pages_cited() -> set[int]:
    """Union of every ``source_page`` referenced across all data files."""
    cited: set[int] = set()

    def _walk(node):
        if isinstance(node, dict):
            if "source_page" in node:
                try:
                    cited.add(int(node["source_page"]))
                except (TypeError, ValueError):
                    pass
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for v in node:
                _walk(v)

    for name in DATA_FILES:
        try:
            _walk(load(name))
        except FileNotFoundError:
            continue
    return cited


def audit_pages(doc_dir: Path) -> dict:
    """Flag pages that discuss signals the data layer cares about but
    are not cited anywhere under ``data/``."""
    pages_dir = doc_dir / "pages"
    if not pages_dir.is_dir():
        return {"error": f"pages/ dir not found under {doc_dir}"}

    cited = _data_pages_cited()

    gaps: list[dict] = []
    total_pages = 0
    for page_json in sorted(pages_dir.glob("page_*.json")):
        total_pages += 1
        data = json.loads(page_json.read_text(encoding="utf-8"))
        raw = (data.get("raw_text") or "")
        signals = _page_signals(raw)
        if not signals:
            continue
        pn = int(data.get("page_number", 0))
        if pn and pn not in cited:
            gaps.append({
                "page_number": pn,
                "signals": sorted(signals),
                "raw_text_excerpt": raw[:160].replace("\n", " "),
            })

    return {
        "doc_dir": str(doc_dir),
        "total_pages_scanned": total_pages,
        "pages_cited_by_data": sorted(cited),
        "potential_gaps": gaps,
    }


# ── Version audit ────────────────────────────────────────────────────────────

def audit_versions() -> dict:
    versions: dict[str, int] = {}
    for name in DATA_FILES:
        try:
            versions[name] = version_of(name)
        except FileNotFoundError:
            versions[name] = -1
    return versions


# ── Output formatting ────────────────────────────────────────────────────────

def _format_report(eval_rep: dict, page_rep: dict, versions: dict) -> str:
    out: list[str] = []
    out.append("=" * 70)
    out.append("DATA LAYER AUDIT")
    out.append("=" * 70)

    out.append("\n[versions]")
    for name, ver in sorted(versions.items()):
        out.append(f"  data/{name}.json  v{ver}")

    out.append("\n[eval coverage]")
    out.append(f"  total eval questions: {eval_rep['total']}")
    for cat, stats in sorted(eval_rep["by_category"].items()):
        pct = (100.0 * stats["hits"] / stats["total"]) if stats["total"] else 0.0
        out.append(
            f"  {cat:16s} total={stats['total']:3d}  routed={stats['routed']:3d}  "
            f"HITs={stats['hits']:3d}  ({pct:5.1f}% covered)"
        )

    if eval_rep["unrouted_ids"]:
        out.append("\n  ── UNROUTED (no intent detector matched) ──")
        for q in eval_rep["unrouted_ids"][:15]:
            out.append(f"    {q['id']} [{q['category']:14s}] {q['question'][:100]}")
        if len(eval_rep["unrouted_ids"]) > 15:
            out.append(f"    … and {len(eval_rep['unrouted_ids']) - 15} more")

    if eval_rep["routed_but_miss_ids"]:
        out.append("\n  ── ROUTED BUT DATA MISS (detector matched, tool returned MISS) ──")
        for q in eval_rep["routed_but_miss_ids"][:15]:
            out.append(f"    {q['id']} [{q['intent']:18s}] {q['question'][:100]}")

    out.append("\n[page-level gaps]")
    if "error" in page_rep:
        out.append(f"  {page_rep['error']}")
    else:
        out.append(f"  scanned {page_rep['total_pages_scanned']} pages; "
                   f"{len(page_rep['pages_cited_by_data'])} cited by data/")
        gaps = page_rep["potential_gaps"]
        if not gaps:
            out.append("  NO GAPS detected — every page with numeric/polarity signals is cited.")
        else:
            out.append(f"  {len(gaps)} potential gap(s):")
            for g in gaps[:20]:
                sigs = ",".join(g["signals"])
                out.append(f"    p{g['page_number']:03d} [{sigs}] {g['raw_text_excerpt']}")
            if len(gaps) > 20:
                out.append(f"    … and {len(gaps) - 20} more")

    out.append("\n" + "=" * 70)
    return "\n".join(out)


# ── Main ────────────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Audit the data layer vs eval + pages")
    p.add_argument("--doc-dir", type=Path, default=None,
                   help="Path to an ingested document directory (contains pages/, images/, original.pdf). "
                        "If omitted, page-level audit is skipped.")
    p.add_argument("--eval",    type=Path,
                   default=_REPO_ROOT / "docs" / "omnipro220_eval_dataset.json",
                   help="Path to the eval dataset JSON")
    p.add_argument("--json",    action="store_true", help="Emit JSON instead of human-readable text")
    args = p.parse_args(argv)

    eval_rep = audit_eval_coverage(args.eval)
    page_rep: dict
    if args.doc_dir is not None:
        page_rep = audit_pages(args.doc_dir)
    else:
        page_rep = {"total_pages_scanned": 0, "pages_cited_by_data": [], "potential_gaps": []}
    versions = audit_versions()

    if args.json:
        print(json.dumps(
            {"versions": versions, "eval_coverage": eval_rep, "pages": page_rep},
            indent=2, default=str,
        ))
    else:
        print(_format_report(eval_rep, page_rep, versions))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

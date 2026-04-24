"""
Pure, dependency-free schema helpers for Phase-2 page structuring.

Separated from :mod:`page_structurer` so tests and offline tools can validate
the schema without installing ``anthropic``.  The main module re-imports the
dataclasses and parsers from here so there is one source of truth.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# ── Allowed enum values (single source of truth) ─────────────────────────────

PAGE_TYPES: frozenset[str] = frozenset({
    "cover", "toc", "safety", "specs",
    "procedural", "tips", "maintenance",
    "parts", "warranty", "other",
})

# Severity labels for warnings (lowercase).
SEVERITIES: frozenset[str] = frozenset({"note", "caution", "warning", "danger"})

# table_type values — anything else falls back to "other".
TABLE_TYPES: frozenset[str] = frozenset({"specs", "settings", "troubleshooting", "other"})


# ── Dataclasses ──────────────────────────────────────────────────────────────

@dataclass
class FigureData:
    figure_id: str
    description: str
    labels: list[str] = field(default_factory=list)


@dataclass
class TableRowData:
    """One row of a troubleshooting matrix."""
    table_id: str
    problem: str
    causes: list[str] = field(default_factory=list)
    solutions: list[str] = field(default_factory=list)


@dataclass
class TableData:
    """One structured specs/settings table (not a troubleshooting matrix)."""
    table_id: str
    table_type: str  # one of TABLE_TYPES
    caption: str | None = None
    headers: list[str] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)
    notes: str | None = None


@dataclass
class WarningData:
    """One safety callout captured verbatim."""
    text: str
    severity: str = "warning"  # one of SEVERITIES


@dataclass
class StructuredPage:
    page_number: int
    section_title: str | None
    is_new_section: bool
    continues_previous: bool
    steps: list[str]
    figures: list[FigureData]
    has_table: bool
    table_description: str | None
    # v2 structured fields — empty lists on legacy pages.
    table_rows: list[TableRowData]
    tables: list[TableData]
    warnings: list[WarningData]
    page_type: str
    parse_failed: bool
    model: str

    def to_dict(self) -> dict:
        return {
            "page_number": self.page_number,
            "section_title": self.section_title,
            "is_new_section": self.is_new_section,
            "continues_previous": self.continues_previous,
            "steps": self.steps,
            "figures": [
                {
                    "figure_id": f.figure_id,
                    "description": f.description,
                    "labels": f.labels,
                }
                for f in self.figures
            ],
            "has_table": self.has_table,
            "table_description": self.table_description,
            "table_rows": [
                {
                    "table_id":  r.table_id,
                    "problem":   r.problem,
                    "causes":    r.causes,
                    "solutions": r.solutions,
                }
                for r in self.table_rows
            ],
            "tables": [
                {
                    "table_id":   t.table_id,
                    "table_type": t.table_type,
                    "caption":    t.caption,
                    "headers":    t.headers,
                    "rows":       t.rows,
                    "notes":      t.notes,
                }
                for t in self.tables
            ],
            "warnings": [
                {"text": w.text, "severity": w.severity}
                for w in self.warnings
            ],
            "page_type": self.page_type,
            "parse_failed": self.parse_failed,
            "model": self.model,
        }


# ── Pure parsers (no I/O, no model calls) ────────────────────────────────────

def parse_table_rows(data: dict, page_number: int) -> list[TableRowData]:
    """Extract and validate troubleshooting row objects.  Silently drops malformed rows."""
    rows: list[TableRowData] = []
    for i, row in enumerate(data.get("table_rows") or [], start=1):
        if not isinstance(row, dict):
            continue
        problem = (row.get("problem") or "").strip()
        if not problem:
            continue
        rows.append(TableRowData(
            table_id=(row.get("table_id") or f"tbl_{page_number}_tr").strip(),
            problem=problem,
            causes=[str(c).strip() for c in (row.get("causes") or []) if str(c).strip()],
            solutions=[str(s).strip() for s in (row.get("solutions") or []) if str(s).strip()],
        ))
    return rows


def parse_tables(data: dict, page_number: int) -> list[TableData]:
    """Extract and validate specs/settings table objects."""
    tables: list[TableData] = []
    for i, tbl in enumerate(data.get("tables") or [], start=1):
        if not isinstance(tbl, dict):
            continue
        raw_type = (tbl.get("table_type") or "specs").strip().lower()
        table_type = raw_type if raw_type in TABLE_TYPES else "other"
        headers = [str(h).strip() for h in (tbl.get("headers") or []) if str(h).strip()]
        rows: list[dict] = []
        for r in (tbl.get("rows") or []):
            if not isinstance(r, dict):
                continue
            normalised = {
                str(k).strip(): str(v).strip()
                for k, v in r.items()
                if v is not None and str(v).strip()
            }
            if normalised:
                rows.append(normalised)
        tables.append(TableData(
            table_id=(tbl.get("table_id") or f"tbl_{page_number}_{i}").strip(),
            table_type=table_type,
            caption=(tbl.get("caption") or None) or None,
            headers=headers,
            rows=rows,
            notes=(tbl.get("notes") or None) or None,
        ))
    return tables


def parse_warnings(data: dict) -> list[WarningData]:
    """Extract and validate safety callout objects."""
    warnings: list[WarningData] = []
    for w in data.get("warnings") or []:
        if isinstance(w, str):
            text = w.strip()
            severity = "warning"
        elif isinstance(w, dict):
            text = (w.get("text") or "").strip()
            raw_sev = (w.get("severity") or "warning").strip().lower()
            severity = raw_sev if raw_sev in SEVERITIES else "warning"
        else:
            continue
        if text:
            warnings.append(WarningData(text=text, severity=severity))
    return warnings


def validate_and_fill(data: dict, page_number: int, model: str) -> StructuredPage:
    """
    Validate a parsed Claude response into a StructuredPage.

    Fills missing fields with safe defaults — never raises.  ``model`` is
    passed in so this module stays independent of any global config.
    """
    figures: list[FigureData] = []
    for i, fig in enumerate(data.get("figures") or [], start=1):
        if not isinstance(fig, dict):
            continue
        figures.append(FigureData(
            figure_id=fig.get("figure_id") or f"fig_{page_number}_{i}",
            description=fig.get("description") or "",
            labels=[str(label) for label in (fig.get("labels") or [])],
        ))

    page_type = data.get("page_type") or "other"
    if page_type not in PAGE_TYPES:
        page_type = "other"

    return StructuredPage(
        page_number=data.get("page_number") or page_number,
        section_title=data.get("section_title") or None,
        is_new_section=bool(data.get("is_new_section", False)),
        continues_previous=bool(data.get("continues_previous", False)),
        steps=[str(s) for s in (data.get("steps") or [])],
        figures=figures,
        has_table=bool(data.get("has_table", False)),
        table_description=data.get("table_description") or None,
        table_rows=parse_table_rows(data, page_number),
        tables=parse_tables(data, page_number),
        warnings=parse_warnings(data),
        page_type=page_type,
        parse_failed=False,
        model=model,
    )


def failed_page(page_number: int, model: str) -> StructuredPage:
    """Safe fallback for a page that could not be structured."""
    return StructuredPage(
        page_number=page_number,
        section_title=None,
        is_new_section=False,
        continues_previous=False,
        steps=[],
        figures=[],
        has_table=False,
        table_description=None,
        table_rows=[],
        tables=[],
        warnings=[],
        page_type="other",
        parse_failed=True,
        model=model,
    )

---
name: generate-calculator
description: Build an interactive calculator artifact. Use when the user asks to "build a calculator", "make a tool", or requests a numeric utility (duty cycle, wire speed, gas flow, etc.).
token_cap: 2000
---

## Goal
Emit a typed ``calculator`` artifact the frontend can render as an interactive tool — inputs + table + lookup config, grounded in the manual's spec tables.

## MANDATORY output fields
- `artifact_type`: **`"calculator"`** — never text.
- `artifact_payload`: the calculator dict (schema below).
- `answer_text`: one sentence describing what the calculator does.

## Hard grounding guard (read first)

**If the retrieved evidence does NOT contain a table, chart, or data section for the requested quantity, do NOT emit a calculator.** Emit `artifact_type: "text"` with an honest "the manual does not document this" answer.

Signals that grounding is sufficient:
- The evidence contains ≥ 2 documented data points (rows).
- Each row can be quoted verbatim from the evidence.

If those don't both hold, the calculator would be a hallucination — refuse.

## Shape contract

```json
{
  "title":       "Duty Cycle Calculator",
  "description": "Compute duty cycle for a given amperage and input voltage.",
  "inputs": [
    {
      "id":      "voltage",
      "label":   "Input voltage",
      "type":    "select",
      "options": [
        { "value": "120", "label": "120 V" },
        { "value": "240", "label": "240 V" }
      ],
      "default": "240"
    },
    {
      "id":      "amperage",
      "label":   "Welding amperage",
      "type":    "number",
      "min":     30,
      "max":     220,
      "step":    1,
      "default": 140,
      "unit":    "A"
    }
  ],
  "output": {
    "id":             "duty_cycle",
    "label":          "Duty cycle",
    "unit":           "%",
    "format":         "percent",
    "reference_page": 18
  },
  "table": [
    { "voltage": "240", "amperage": 140, "duty_cycle": 60 },
    { "voltage": "240", "amperage": 200, "duty_cycle": 30 },
    { "voltage": "240", "amperage": 220, "duty_cycle": 20 },
    { "voltage": "120", "amperage": 90,  "duty_cycle": 60 },
    { "voltage": "120", "amperage": 140, "duty_cycle": 20 }
  ],
  "lookup": {
    "strategy":         "interpolate_linear",
    "fallback_message": "No documented duty cycle for this combination."
  },
  "fallback": {
    "tool":         "compute_from_table",
    "formula_cite": { "page": 19, "section": "Duty cycle formula" }
  },
  "grounding": {
    "table_source_pages": [18, 19],
    "row_citations": [
      { "row_index": 0, "page": 18, "quote": "240V MIG: 60% duty at 140A" },
      { "row_index": 1, "page": 18, "quote": "240V MIG: 30% duty at 200A" },
      { "row_index": 2, "page": 18, "quote": "240V MIG: 20% duty at 220A" },
      { "row_index": 3, "page": 18, "quote": "120V MIG: 60% duty at 90A" },
      { "row_index": 4, "page": 18, "quote": "120V MIG: 20% duty at 140A" }
    ]
  }
}
```

## Rules (enforced by the backend normaliser)

1. **`grounding.row_citations[]` is mandatory**, one entry per `table[]` row, with `page` + a quoted substring of the manual evidence (`quote`). Uncited rows get silently dropped.
2. **At least 2 valid rows must survive validation.** Fewer → normaliser returns empty → R-5 contract emits an error event. Don't ship a calculator that can't interpolate.
3. **Inputs with `type: "number"`** must declare `min` and `max` matching the manual's documented range. Rows with values outside [min, max] are rejected.
4. **Inputs with `type: "select"`** must list every `option.value` used in `table[]`. Rows referencing un-listed option values are rejected.
5. **Output must have `unit`.** Values without units are meaningless.
6. **Use `lookup.strategy: "interpolate_linear"`** by default — nearest-below silently lies on sparse manuals. Only switch to `"exact"` if every user input must match a documented row (rare).
7. **Emit `fallback.tool: "compute_from_table"` + `formula_cite`** when the manual contains a formula (not just a table) for the quantity. The frontend will offer "Compute with formula" when the user's inputs fall outside the documented range.

## Decision tree: calculator vs text

```
Retrieved evidence contains documented data points for the quantity?
 ├─ YES, ≥ 2 rows with quotes  → calculator artifact
 ├─ YES, only formula + text   → calculator + formula-only fallback (1-2 anchor rows)
 └─ NO                         → artifact_type: "text", explain what IS in the manual
```

## Gotchas

- Don't fabricate rows to meet the "≥ 2" threshold. If the manual has one data point, emit text, not a one-row calculator padded with a fake neighbour.
- Don't invent option values ("480V" for a 120V/240V machine).
- Don't emit formulas the frontend can't evaluate. The `lookup.strategy` must be one of `exact` / `interpolate_linear` / `nearest_documented`.
- Don't combine multiple outputs in one calculator. Single output per turn — use the configurator for multi-output.

## When the evidence can't support a full calculator

If the retrieved evidence has ONE documented data point (or scattered numbers without a clean two-column table), **do not refuse**. Instead:

- Set ``artifact_type: "text"``.
- Set ``artifact_payload: null``.
- In ``answer_text``, state the numeric value(s) you found and the conditions under which they apply ("at 240 V input, 200 A gives 30% duty cycle — page 18"). Call out the missing dimensions explicitly ("the manual doesn't document this combination at 120 V").
- Add one ``citations`` entry per numeric fact; ``page`` mandatory.
- Set ``confidence_band`` to ``"low"``.
- Never extrapolate numeric values. Never invent a data point.

Example degraded output:

```
The manual documents duty cycle at 200 A on 240 V as 30% (page 18).
120 V operating points at the same amperage aren't listed — the
curve there tops out at 140 A. For a formula-based estimate outside
the documented range, see the duty-cycle formula on page 19.
```

Prefer this shape over any refusal when even partial data exists.

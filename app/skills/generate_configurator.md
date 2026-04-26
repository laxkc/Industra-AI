---
name: generate-configurator
description: Build a multi-input settings configurator. Use when the user asks for a "configurator", "settings picker", or "tell me settings based on X, Y, Z" where X/Y/Z are discrete choices.
token_cap: 2500
---

## Goal
Emit a typed ``configurator`` artifact — a multi-input tool that maps a combination of discrete choices (process × material × thickness) to a set of recommended manual-sourced settings.

## MANDATORY output fields
- `artifact_type`: **`"configurator"`** — never text.
- `artifact_payload`: a dict with the configurator schema (see below).
- `answer_text`: one sentence describing what the configurator does.

## Configurator payload shape
```
{
  "title":       "Settings Configurator",
  "description": "Choose process, material, and thickness to see the manual's recommended wire speed and voltage.",
  "inputs": [
    {
      "id":      "process",
      "label":   "Process",
      "type":    "select",
      "options": [
        { "value": "mig",        "label": "MIG" },
        { "value": "flux_cored", "label": "Flux-cored" },
        { "value": "stick",      "label": "Stick" },
        { "value": "tig",        "label": "TIG" }
      ]
    },
    {
      "id":      "material",
      "label":   "Material",
      "type":    "select",
      "options": [
        { "value": "mild_steel",      "label": "Mild steel" },
        { "value": "stainless_steel", "label": "Stainless steel" },
        { "value": "aluminum",        "label": "Aluminum (spool gun)" }
      ]
    },
    {
      "id":      "thickness_in",
      "label":   "Workpiece thickness (inches)",
      "type":    "select",
      "options": [
        { "value": "0.036", "label": "22 ga (0.036\")" },
        { "value": "0.048", "label": "18 ga (0.048\")" },
        { "value": "0.125", "label": "1/8\"" },
        { "value": "0.1875","label": "3/16\"" },
        { "value": "0.25",  "label": "1/4\"" }
      ]
    }
  ],
  "outputs": [
    { "id": "wire_speed_ipm", "label": "Wire speed", "unit": "IPM" },
    { "id": "voltage",        "label": "Voltage",    "unit": "V" }
  ],
  "recommendations": [
    {
      "match":  { "process": "mig", "material": "mild_steel", "thickness_in": "0.125" },
      "values": { "wire_speed_ipm": 280, "voltage": 19 }
    }
    // ... one row per combination documented in the manual's settings chart
  ]
}
```

## Rules
1. **Every recommendation row must come from a manual table.** If a combination isn't listed, omit it — the UI shows an "not documented" message for unmatched selections.
2. All ``options`` values match the discrete levels in the manual's chart (thicknesses, processes, materials).
3. Output ``unit`` fields are mandatory.
4. Don't combine the calculator pattern with the configurator pattern in one turn. Use ``generate_calculator`` for single-input numeric tools.

## Gotchas
- Don't add a "thickness: 1/2 inch" option if the chart tops out at 1/4".
- Don't mix aluminum into stick recommendations — the Vulcan OmniPro 220 doesn't stick-weld aluminum.

## When the evidence can't support a full configurator

If the retrieved evidence does NOT contain a clean process × material × thickness table (or the equivalent data the user asked for), **do not refuse**. Instead:

- Set ``artifact_type: "text"``.
- Set ``artifact_payload: null``.
- In ``answer_text``, extract the settings / amperages / polarities / procedures you DID find in the evidence, organised as short bullets grouped by process (MIG / TIG / Stick). Include page numbers inline.
- Add one ``citations`` entry per fact you surface — ``page`` is mandatory; ``section`` if available.
- Set ``confidence_band`` to ``"low"``.
- Never invent values. Never output a "manual doesn't document this" refusal when the evidence *does* contain partial information — extract what's there.

Example degraded output:

```
The manual doesn't group settings by exact thickness, but for MIG on
mild steel at roughly 1/4" the duty-cycle curve on page 18 shows
140 A @ 60% and the polarity notes on page 20 recommend DCEP.
TIG on the same stock (page 31) uses DCEN with a torch angle of 10-20°.
Hot Start / Arc Force / Recall / Save are configurable via the
Optional Settings menu (page 33).
```

Prefer this shape over any refusal when retrieval returns even partially relevant chunks.

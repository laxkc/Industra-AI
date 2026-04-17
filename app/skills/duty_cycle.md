---
version: 1
last_updated: 2026-04-17
intent: duty_cycle
preferred_output: calculator
token_cap: 300
---
# Duty Cycle Skill

## When used

Questions that ask for a rated duty cycle, welding minutes, rest
minutes, or the "how long can I weld continuously?" class of question.

## Required evidence

- A `data_hits[]` entry from `run_calculator` with `calculator` in
  `{"duty_cycle", "rest_time", "safe_current_range"}`.

## Output rules

- Lead with one sentence stating the exact rated point:
  "At 200 A on 240 VAC, the MIG duty cycle is 25%."
- Follow with the derived timings, verbatim from the tool payload:
  "The welder can run for 2.5 minutes per 10-minute window, then must
  rest for 7.5 minutes."
- If the tool returned `MISS` with suggestions, state that the exact
  current is not a rated point and list the two nearest rated points
  with their duty-cycle percentages. Never extrapolate.
- If the tool returned `INPUT_OUT_OF_RANGE`, state the rated envelope
  (e.g. "30–220 A") and say the input is outside it.

## Citations

- Always cite `source_pages` from the tool's provenance — typically
  page 7 (Specifications) or page 19 (Duty Cycle explanation).

## Artifact payload

When `OutputType == CALCULATOR`, populate `artifact_payload` with:

```
{
  "machine_model":       "...",
  "process":             "MIG" | "TIG" | "Stick" | "FCAW",
  "input_voltage":       "120 VAC" | "240 VAC",
  "current_amps":        <number>,
  "duty_cycle_percent":  <0..100>,
  "welding_minutes":     <number>,
  "rest_minutes":        <number>
}
```

These keys exactly mirror the `run_calculator` HIT payload so the
frontend `CalculatorArtifact` can render without remapping.

## Fallback behavior

- Never guess a duty cycle that isn't in the tool payload.
- If the user asks a duty-cycle question without specifying amperage,
  run the `safe_current_range` calculator and return the envelope; add
  `"missing_amperage"` to `unresolved[]`.

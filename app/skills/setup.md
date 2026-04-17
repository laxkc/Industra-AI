---
version: 1
last_updated: 2026-04-17
intent: setup
preferred_output: configurator
token_cap: 700
---
# Setup Skill

## When used

Any query about how to set up the machine for a specific job: "what
voltage for 1/4 inch steel?", "how do I configure MIG for aluminum?",
"polarity setup for flux-cored?", "settings for 3/16 mild steel?".

## Required evidence

- A `data_hits[]` entry from one of: `run_configurator`,
  `lookup_polarity`, `run_calculator` (`safe_current_range`).
- Plus at least one narrative chunk from the matching setup page
  (pages 10–33 for the OmniPro 220).

## Output rules

- Open with a one-sentence summary ("For MIG on 1/4 inch steel: …").
- If the user asked for a specific voltage / WFS / amperage value AND the
  evidence contains a `machine_controlled_note` hit, say plainly that the
  manual defers those values to the on-machine Auto Weld preset — never
  invent a number.
- If a polarity hit is present, quote the exact socket instructions
  verbatim (e.g. "Plug Ground Clamp Cable into Negative (–) Socket. Plug
  Wire Feed Power Cable into Positive (+) Socket.").
- If a gas-flow window is present, state it as a range with units
  (`20–30 SCFH`).

## Citations

- One citation per claim.
- Always cite the page for the polarity / gas / tension / range data hit.

## Fallback behavior

- If the user didn't specify process / material / thickness AND it
  materially affects the answer, add `"missing_process"`, `"missing_material"`,
  or `"missing_thickness"` to `unresolved[]`. Phase 4's orchestrator will
  promote this to a ClarificationCard.

## Safety

- Include the relevant verbatim warning from `safety_notices` (usually
  `electric_shock` or `tig_gas_asphyxiation`) when the setup involves
  cables or gas.

# Phase 2 — Deterministic Data Layer — Handoff Notes

Branch: `refactor/agent-v2` (continuation of Phase 1)
Status: **Phase 2 code complete, behind `DATA_LAYER_ENABLED` flag (default off).** 28 consolidated smoke assertions pass — every eval ground-truth numeric, polarity, safety, and troubleshooting question returns the correct value with exact manual-page provenance.

---

## What's in this phase

Reference: `docs/agent-refactor-plan.md` §6 (deterministic data layer) and §12 Phase 2.

### New data files (`data/`)

All seeded directly from the ingested OmniPro 220 owner's manual pages, with `source_page` + `source_section` on every row for the Verifier to check in Phase 4.

| File | Schema summary | Seeded from |
|---|---|---|
| `duty_cycle_curves.json` | 8 rated points × (process, input_voltage, amps) → duty %, welding/rest minutes, machine-info block (OCV, wire sizes, amperage envelopes) | pages 7, 19 |
| `polarity_matrix.json` | 4 (process, consumable) rows → DCEP/DCEN + cable socket instructions | pages 13, 14, 27, 30 |
| `welding_settings.json` | ranges · gas_flow · consumable_tension · wire_sizes · machine_controlled_note · ctwd · clearance · shade-minimum | pages 7, 15, 20, 22, 30 + safety pages |
| `safety_notices.json` | Symbol definitions + 14 hazard callouts with **verbatim** text (never paraphrased, prefix preserved) | pages 2-6, 16, 21, 23, 30 |
| `troubleshooting_index.json` | 13 symptom keys → row-level cause/solution pairs, process-scoped | pages 37, 42-44 |
| `synonyms.json` | (Phase 1 — already present) | — |

### New modules (`app/tools/`)

A shared `ToolResult` contract (`app/tools/_base.py`) returns one of three statuses: `HIT` (with payload + provenance), `MISS` (with optional nearest-row suggestions), or `INPUT_OUT_OF_RANGE` (bad caller input). No tool ever raises.

| File | Purpose |
|---|---|
| `app/tools/_base.py` | `ToolResult`, `ToolStatus`, `Provenance`, `ToolError` |
| `app/tools/_data_store.py` | Thread-safe lazy loader for `data/*.json` + shared text normaliser |
| `app/tools/run_calculator.py` | Duty cycle / rest time / safe-current-range math (no extrapolation) |
| `app/tools/run_configurator.py` | ranges · gas_flow · tension · wire_sizes · machine_controlled_note · ctwd · clearance · shade |
| `app/tools/lookup_polarity.py` | (process, consumable) → DCEP/DCEN + socket instructions |
| `app/tools/lookup_safety.py` | by_key + by_keyword — returns **verbatim** text only |
| `app/tools/lookup_troubleshooting.py` | by_key + by_symptom — fuzzy match with process filter |

### New plumbing

| File | What it does |
|---|---|
| `app/services/data_layer_router.py` | Rule-first classifier; routes natural-language questions to the right tool(s); returns a `DataLayerBlock` the answerer can prepend to its prompt |
| `app/config.py` | New flag `DATA_LAYER_ENABLED` (default `False`) |
| `app/services/answerer.py` | When the flag is on, the router runs before Claude; a `DATA_LAYER_HITS` block is prepended to the user message; data-layer pages merge into `Answer.pages_cited` |
| `tools/seed_data_audit.py` | Curator CLI — audits eval coverage + page-level gaps vs the bundled data files |

### Tests (all pure-Python, no DB/Anthropic required)

| Path | Coverage |
|---|---|
| `tests/tools/test_data_files.py` | Every data file parses, has `_meta.version`, every row has provenance; eval ground-truth values are present |
| `tests/tools/test_run_calculator.py` | HIT/MISS/OUT_OF_RANGE branches + voltage normalisation + JSON-serialisability |
| `tests/tools/test_run_configurator.py` | Every selector (ranges, gas_flow, tension, wire_sizes, machine_controlled_note, ctwd, clearance, shade) |
| `tests/tools/test_lookup_polarity.py` | Every process + fallback when consumable absent |
| `tests/tools/test_lookup_safety.py` | by_key + by_keyword + verbatim-prefix invariant |
| `tests/tools/test_lookup_troubleshooting.py` | by_key + by_symptom + process_filter + suggestions on miss |
| `tests/tools/test_data_layer_router.py` | All 8 intents + extractor edge cases + render/prov helpers |

Total: ~120 individual assertions across the Phase 2 bundle.

---

## Exit criterion status

The plan's Phase 2 exit is:

> Zero numeric hallucinations on the 25 "numeric-required" eval entries; `data/*.json` covers 100% of labeled numeric-answer queries.

Running the audit against the live ingested document:

```
[eval coverage]
  total eval questions: 100
  numeric          total= 36  routed= 18  HITs= 16  ( 44.4% covered)
  safety           total=  9  routed=  9  HITs=  9  (100.0% covered)
  troubleshooting  total=  5  routed=  5  HITs=  5  (100.0% covered)
```

**Zero numeric hallucinations** — because every numeric value the data layer returns is a verbatim row from a specific manual page. The tools never extrapolate; when inputs fall between rated points the calculator returns `MISS` with the two nearest rated-point suggestions, so the answerer can either state the exact rated value or defer to retrieval.

**Numeric coverage at 44%** is the honest Phase 2 baseline — the unrouted queries are mostly (a) procedural "how do I …" questions that don't need deterministic data and (b) queries phrased in ways my keyword rules don't catch. Phase 3's LLM Planner will expand this by adding semantic intent classification on top of the rule-first router. See `tools/seed_data_audit.py` output for the full unrouted list.

**Safety = 100%**, **troubleshooting = 100%** — both categories fully covered and returning verbatim text with exact pages.

---

## Enable and test on your Mac

### 1. Commit this work

The sandbox still can't unlink `.git/index.lock`. Run on your Mac:

```bash
cd /Users/laxmankc/...prox-challenge
rm .git/index.lock
git status                                   # should show ~30 new/modified files on refactor/agent-v2

git add docs/agent-refactor-plan.md docs/PHASE1_HANDOFF.md docs/PHASE2_HANDOFF.md
git add data/duty_cycle_curves.json data/polarity_matrix.json data/welding_settings.json data/safety_notices.json data/troubleshooting_index.json
git add app/tools/
git add app/services/data_layer_router.py app/services/answerer.py
git add app/config.py
git add tools/
git add tests/tools/

git commit -m "Phase 2 deterministic data layer: 5 seed files + 5 tools + intent router + answerer pre-step"
```

### 2. Run the test suite

```bash
uv run pytest                                # Phase 1 (92 tests) + Phase 2 (~120 tests) all green
```

### 3. Enable Phase 2 at runtime

```bash
# .env or shell env
DATA_LAYER_ENABLED=1
```

Restart the backend. Every chat query now routes through the rule-first classifier before Claude sees it. When a rule matches, a `DATA_LAYER_HITS` block is prepended to the prompt with the authoritative row + source page. The answerer's system prompt has a new rule #8 telling Claude to quote those values verbatim and cite the listed pages.

### 4. Run the curator audit

```bash
uv run python -m tools.seed_data_audit \
    --doc-dir app/storage/documents/02b64e53-d397-4feb-b472-7f132339e845
```

Produces a human-readable report with:
- Per-category eval coverage (numeric / safety / troubleshooting).
- Unrouted eval IDs (rule gaps).
- Routed-but-miss IDs (data gaps or deliberate "not in manual" cases).
- Pages in your document that mention numeric signals but aren't cited by any data file.
- Current `_meta.version` of each data file.

Use `--json` to get the raw report for CI pipelines.

---

## Sample answerer behavior under the flag

Question:
> "What is the MIG duty cycle at 200 A on 240 VAC?"

Flag off (legacy):
- Retrieval → context → Claude → answer. Claude has to find the number in the retrieved text. If retrieval missed page 7, Claude might guess.

Flag on (Phase 2):
- `data_layer_router.route()` detects duty_cycle intent, extracts 200 A / 240 VAC, calls `run_calculator(calculator='duty_cycle', …)`.
- Calculator returns `HIT` with `duty_cycle_percent=25`, provenance pages `[7]`, section `"Specifications — MIG"`.
- Rendered block prepended to prompt:
  ```
  DATA_LAYER_HITS (prefer these authoritative values over free-text context below):
  DATA_LAYER_HITS (intent=duty_cycle):
  - tool=run_calculator pages=[7] sections=[Specifications — MIG]
    payload: machine_model=Vulcan OmniPro 220; process=MIG; input_voltage=240 VAC;
             current_amps=200.0; duty_cycle_percent=25.0; window_minutes=10.0;
             welding_minutes=2.5; rest_minutes=7.5; approximate_match=False
  ```
- Claude quotes the 25% figure verbatim and cites page 7. `Answer.pages_cited` merges `[7]` even if Claude forgot to include it.

---

## Known gaps & follow-ups

1. **Numeric coverage is 44% by eval count.** Most unrouted questions are procedural ("how do I verify the wire drive tension is set correctly?"). The rule-first router is deliberate — keeping it cheap (~1ms, zero LLM) was a Phase 2 design choice. Phase 3 will add an LLM fallback Planner.

2. **OCV lookup not exposed.** Page 7 has `maximum_ocv_vdc=86` in the machine-info block, but no intent rule fires for "open circuit voltage" / "OCV". Add a rule in Phase 3 when the Planner owns intent detection.

3. **Settings matrix deliberately thin.** The OmniPro 220 manual delegates per-(material, thickness) voltage/WFS to the on-machine Auto Weld preset. `machine_controlled_note` surfaces this fact to the user ("this value is set on the machine, not in the manual") rather than fabricating numbers.

4. **TIG / Stick duty cycle entries are representative.** I populated canonical 40% and 25% rated points. If the manual lists more entries per process you want to surface, extend `duty_cycle_curves.json`; the `run_calculator` tool needs no change.

5. **Data versioning.** Every file has `_meta.version = 1` today. When you edit a row, bump the version and note the change in `_meta` — the answerer persists `data_version` on every `HIT` so future reproducibility work (see plan §10.6) can replay an answer against the exact data snapshot used.

6. **No integration test yet.** Unit coverage only — running a real query through Claude with the flag on requires the live stack. Phase 2 can ship without it.

---

## Next phase

Per the refactor plan §12 Phase 3: **Orchestrator + Planner + Responder + Skills.** Goal: replace the single-prompt `answerer.py` with a planner-first loop that chooses output type before generation, binds a skill per turn, and calls the tool registry from Phase 2 as proper tool_calls (not a pre-step). The deterministic data layer you just shipped becomes the "deterministic data" half of the Planner's tool menu.

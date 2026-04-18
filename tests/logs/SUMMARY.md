# Prox Backend — Test-Run Summary

**Run date:** 2026-04-18
**Branch:** `refactor/web-v2`
**Runner:** `uv run pytest` (Python 3.13, pytest 8.x)
**Scope:** every category in `docs/backend-testing-plan.md` that maps to an existing test module under `tests/`. Integration-gated tests (marked `PROX_RUN_INTEGRATION=1`) are skipped — they need live Postgres + Weaviate + Anthropic, which the plan classifies as nightly.

## Current status

**550 passed / 0 failed / 4 skipped.** Log: [06_full_after_fix.log](06_full_after_fix.log).

The 4 skips are the `integration`-marked tests (live Postgres / Weaviate / Anthropic), gated on `PROX_RUN_INTEGRATION=1`.

Per §17 the backend meets the merge gate for every required offline category. Nightly gates (§9 load, §6 live Anthropic, §8 docker failure-injection) remain out of scope for this run.

### Re-run any category

```bash
uv run pytest tests/agents/                                  # §4 unit
uv run pytest tests/security/                                # §11
uv run pytest tests/observability/                           # §14
uv run pytest tests/test_failure_reports.py \
              tests/test_eval_augment.py                     # §15
uv run pytest tests/test_eval_recall.py \
              tests/test_eval_phase5_runner.py               # §6 + §10
uv run pytest                                                # all categories
```

---

## Fixes applied (2026-04-18)

| Plan § | Area | File(s) | Tests recovered |
|---|---|---|---:|
| §14 | Observability `zip(..., strict=True)` vs `trace[1:]` length mismatch | `tests/observability/test_trace_completeness.py` | 5 |
| §15 | Feedback-loop fixture isolation — clear the `app.services.failure_reports` attribute on the parent package, not just `sys.modules` | `tests/test_failure_reports.py` | 2 |
| §4  | Retrieval expansion was single-key-greedy; now round-robin across matched keys and prefers short single-token aliases (`mig ↔ gmaw`) | `app/services/retrieval/expand.py` | 2 |
| §4  | Verifier accepts chunk-only grounding — `is_thin` no longer fires when the answer's numerics are grounded in chunk text | `app/agents/verifier_agent.py` | 1 |
| §4 / §12 | Output agent: plural safety keywords, broader `safety.general` rule, buzzing/noise symptoms, relaxed `setup.for_material` (no preposition required), tightened `image.figure` | `app/agents/output_agent.py` | 5 |
| §11 | Planner `_sanitize_question` scrubs injection patterns + forbidden tokens before they reach `raw_question`, `tool_calls` args, or expansions; fully-scrubbed queries route to GENERAL + retrieval-only | `app/agents/planner.py` | 12 |
| §11 | Test used `model_dump_json()` on a dataclass `Plan` — switched to `json.dumps(plan.to_dict())` | `tests/security/test_prompt_injection.py` | 0 (test bug)* |

*The last row is a test-only fix that wasn't counted separately — it gates whether the §11 planner-hardening tests can run at all.

Total recovered: **27 → 0 failures**.

---

## Per-category results (current)

| # | Plan ref | Category | Passed | Failed | Skipped | Log |
|---|---|---|---:|---:|---:|---|
| 1 | §4  | Unit (agents + tools + ingestion + retrieval + gateway) | 436 | 0 | 0 | [01_unit.log](01_unit.log) |
| 2 | §11 | Security + jailbreak | 55 | 0 | 2 | [02_security.log](02_security.log) |
| 3 | §14 | Observability + replay | 25 | 0 | 2 | [03_observability.log](03_observability.log) |
| 4 | §15 | Feedback loop | 17 | 0 | 0 | [04_feedback.log](04_feedback.log) |
| 5 | §6 + §10 | E2E harness + recall regression | 17 | 0 | 0 | [05_e2e_regression.log](05_e2e_regression.log) |

The per-category logs (`01_unit.log` … `05_e2e_regression.log`) are the original pre-fix captures — retained as evidence of the regressions that drove the fixes above. The authoritative current run is `06_full_after_fix.log`.

---

## Pre-fix snapshot (historical — before fixes landed)

Preserved here for traceability. **Superseded by the Current status section.**

- Unit (§4): 432 passed / 4 failed
- Security + jailbreak (§11): 39 passed / 16 failed
- Observability + replay (§14): 20 passed / 5 failed
- Feedback loop (§15): 15 passed / 2 failed
- E2E + recall regression (§6 + §10): 17 passed / 0 failed

Totals before fixes: 523 passed, 27 failed, 4 skipped (554 collected). Root-cause detail and fix commits are in the "Fixes applied" section above.

---

## Out of scope for this run

- §6  `e2e-live` (live Anthropic) — nightly
- §9  Load + concurrency — nightly
- §8  Failure-injection against docker-compose stack — nightly

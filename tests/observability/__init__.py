"""Observability / replay tests.

Per §14 of docs/backend-testing-plan.md:
  * Trace completeness — every expected `EventType` appears per turn.
  * Timestamp monotonicity — event timestamps never decrease.
  * Replay determinism — same input + same fixtures → byte-identical
    event log (enforced under `_reproducibility` frozen mode).
  * Structured log contract — four required log lines emit per turn.

The trace-level tests can run offline by constructing synthetic event
logs from `app.schemas.agent.EventType`.  True replay-determinism
tests require the full orchestrator + an LLM mock and live under the
`integration` marker.
"""

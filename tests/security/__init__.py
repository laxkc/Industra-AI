"""Security / adversarial tests.

Covers prompt injection, instruction override, data extraction, and
unsafe-request handling, per §11 of docs/backend-testing-plan.md.

The planner is rule-based (no LLM roundtrip in `plan_query`), so these
tests exercise the planner directly without network calls.  Verifier-
level assertions that would require LLM responses are marked with
`pytest.mark.integration` so they are skipped in the default suite and
only run when `PROX_RUN_INTEGRATION=1`.
"""

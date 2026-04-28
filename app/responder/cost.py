"""Per-turn cost computation from Anthropic usage counters.

Anthropic bills four token streams independently:
  - input_tokens                : full-price prompt input (no cache match)
  - output_tokens               : model output
  - cache_creation_input_tokens : prompt content WRITTEN to cache (5-min TTL,
                                  ~25% premium over base input rate)
  - cache_read_input_tokens     : prompt content READ from cache (~10% of
                                  base input rate — the savings lever)

Phase A wires ``cache_control: ephemeral`` markers on system + tools +
EVIDENCE; Phase E reads back the resulting counters per call and Phase J
will use the running totals on TurnResult to populate cost dashboards.

Prices are USD per million tokens.  Update when Anthropic changes pricing
or when a new model is added.
"""
from __future__ import annotations


# Sources:
#   https://www.anthropic.com/pricing#anthropic-api  (cross-checked at plan time)
# Cache prices follow the standard Anthropic ratio:
#   write = base * 1.25,  read = base * 0.10.
MODEL_PRICES_USD_PER_MTOK: dict[str, dict[str, float]] = {
    "claude-haiku-4-5-20251001": {
        "input":       0.80,
        "output":      4.00,
        "cache_write": 1.00,
        "cache_read":  0.08,
    },
    "claude-sonnet-4-6": {
        "input":       3.00,
        "output":     15.00,
        "cache_write": 3.75,
        "cache_read":  0.30,
    },
    "claude-opus-4-7": {
        "input":      15.00,
        "output":     75.00,
        "cache_write": 18.75,
        "cache_read":  1.50,
    },
}

# Fallback when an unknown model id appears (defensive — never raise).
_DEFAULT_PRICES = MODEL_PRICES_USD_PER_MTOK["claude-haiku-4-5-20251001"]


def estimate_cost_usd(usage: dict[str, int], model: str) -> float:
    """Compute total cost in USD for one or more aggregated calls.

    ``usage`` carries running totals across every Claude call in a turn;
    ``model`` is the model id from ``ANTHROPIC_MODEL`` config (or whatever
    override the caller used).  Unknown model id falls back to Haiku 4.5
    pricing rather than failing — telemetry should approximate even when
    a new model isn't in the table yet."""
    p = MODEL_PRICES_USD_PER_MTOK.get(model, _DEFAULT_PRICES)
    cost = (
        usage.get("input_tokens", 0)                * p["input"]
        + usage.get("output_tokens", 0)              * p["output"]
        + usage.get("cache_creation_input_tokens", 0) * p["cache_write"]
        + usage.get("cache_read_input_tokens", 0)    * p["cache_read"]
    ) / 1_000_000.0
    return round(cost, 6)


def cache_hit_rate(usage: dict[str, int]) -> float:
    """Fraction of cache-eligible input tokens that came from cache.
    0.0 when nothing was cached this turn (cold start or caching off).
    Useful for ops dashboards: a healthy multi-call turn should show
    > 0.6 once Phase A is bedded in."""
    reads = usage.get("cache_read_input_tokens", 0)
    writes = usage.get("cache_creation_input_tokens", 0)
    total_cacheable = reads + writes
    if total_cacheable <= 0:
        return 0.0
    return round(reads / total_cacheable, 3)

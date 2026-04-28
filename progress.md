# Refactor Plan v5 — Production-Readiness for the Responder Turn

**Status:** plan / not yet executed
**Author:** plan synthesised through iterative critique (v1 → v5)
**Scope:** the Claude call boundary inside `app/responder/` — cost, latency, correctness, behaviour predictability

---

## 0. Executive summary

Move the responder from "works" to "production-ready" across four pillars. 10 focused phases, ~24 hours of work, splittable into three week-batches. 7 phases address cost + throughput (mostly mechanical changes around the LLM call boundary). 3 phases add quality signals (heuristic, no extra Claude calls).

**Single-sentence intent:** wire prompt caching + restructure the prompt for a stable prefix + add cheap heuristic coverage and grounding gates that calibrate confidence — without adding any Claude calls beyond what the system already makes.

| Phase | Pillar | Effort | Risk | Order |
|---|---|---|---|---|
| F — Phase C drift bug fix | Correctness | 30m | Trivial | Day 1 |
| A — Anthropic prompt caching | Cost | 4h | Medium | Day 1 |
| B — Prompt restructure (stable prefix) | Cost | 1h | Low | Day 2 |
| E — Per-turn cost telemetry | Behavior | 3h | Low | Day 2 |
| C — Evidence packer tightening | Cost + Latency | 3h | Medium | Day 3 |
| D — Pre-call token budget enforcement | Cost + Latency | 2h | Low | Day 3 |
| G — Smarter conversation history packing | Cost | 1h | Low | Day 4 |
| H — Coverage gate (pre-Claude) | Correctness + Behavior | 3h | Low | Day 4 (shadow) |
| I — Grounding verifier (post-Claude) | Correctness + Behavior | 4h | Medium | Day 5 (shadow) |
| J — Confidence calibration | Correctness + Behavior | 2h | Low | Day 6 |
| **TOTAL** | | **~24h** | | **3 weeks part-time** |

---

## 1. The four pillars

| Pillar | Definition | Today's status | Phases that move it |
|---|---|---|---|
| Cost | $ per turn at production volume | Uncontrolled — every retry + memory-loop iteration pays full price; no budget cap | A, C, D, G, E (visibility) |
| Latency | Wall-clock time question → done | Bound by Claude + retries; smaller prompts = faster | C, D, F |
| Correctness | Answer is grounded; confidence is honest | Confidence is whatever Claude says; no verification | F, H, I, J |
| Behavior predictability | Same input → same output / observable failure modes | No telemetry; quality opaque | E, H, I, J |

---

## 2. Phase-by-phase plan

### Phase F — Phase C reroute drift bug fix

**Goal:** restore correct routing for `calculator` and `configurator` intents. Today they over-reroute to `question` because the dispatch map references chunk-type names that don't exist.

#### Background

`app/responder/intent.py` has a dispatch map:

```
_ARTIFACT_INTENT_REQUIRED_CHUNK_TYPES = {
    "configurator": frozenset({"table", "table_specs", "table_settings"}),
    "calculator":   frozenset({"table", "table_specs", "table_settings"}),
    "flowchart":    frozenset({"steps", "table_troubleshooting"}),
    "diagram":      frozenset({"figure", "table"}),
}
```

But `app/ingestion/chunker.py` actually emits chunk types: `text`, `steps`, `figure`, `table`, `table_spec` (singular), `table_troubleshooting`, `warning`. Never emits `table_specs` (plural) or `table_settings`.

Effect: any calc/configurator turn whose retrieval returns only `table_spec` chunks (the common case) gets reroute reason `no_table_or_table_settings_or_table_specs_chunks` → falls through to `question` intent → user gets text instead of an interactive calculator.

#### Specifics

Files touched:
- `app/responder/intent.py` — fix the typo
- `app/main.py` (lifespan) — add a startup assertion
- `tests/test_responder_*.py` — update any test that asserted the old strings

Change:
```
_ARTIFACT_INTENT_REQUIRED_CHUNK_TYPES = {
    "configurator": frozenset({"table", "table_spec"}),
    "calculator":   frozenset({"table", "table_spec"}),
    "flowchart":    frozenset({"steps", "table_troubleshooting"}),
    "diagram":      frozenset({"figure", "table"}),
}
```

Startup assertion: compute the set of chunk-type strings referenced across the dispatch map; assert it's a subset of `chunker.CHUNK_TYPES`. Abort startup with a loud error otherwise — catches future drift at boot, not in production.

#### Risk
Trivial.

#### Success criteria
- All 380 tests pass
- A calc-intent turn whose retrieval contains a `table_spec` chunk no longer reroutes to `question`
- Startup assertion fails fast on future typos

#### Rollback
Revert the single dispatch-map line; remove startup assertion. ~2 minutes.

#### Test strategy
- Unit test: synthetic `RetrievalResult`s with `chunk_type="table_spec"` for a calculator query → assert no reroute fires
- Unit test: assert every value in `_ARTIFACT_INTENT_REQUIRED_CHUNK_TYPES.values()` is a subset of `chunker.CHUNK_TYPES`

#### Effort
30 minutes.

---

### Phase A — Anthropic prompt caching wired

**Goal:** stop paying full Claude price on retries, memory-tool inner loops, and same-evidence repeat calls within a turn. Single biggest cost lever in the plan.

#### Background

Today the codebase sets zero `cache_control` markers anywhere. Anthropic's prompt caching is opt-in — without explicit markers, every API call is billed at full input rate.

What gets re-sent today on a complex turn:
- Primary call (full price)
- Primary retry on empty response (full price, same content)
- Layer-2 no-memory fallback (full price, same content)
- Diagram widen-retry (full price, same content)
- SVG/Mermaid normaliser-hint retry (different content — not cacheable across the boundary)
- Memory-tool inner loop iterations 1–4 (full price each, same prefix)

Potentially 7+ full-price sends of the same evidence + system prompt on one turn.

With ephemeral caching:
- First send writes to cache (~25% cost markup)
- Subsequent sends within 5 min read from cache (~10% of full input price)
- Net savings: 60–80% on multi-call turns

#### Specifics

Files touched:
- `app/claude/client.py` — extend `call_tool_use` and `call_tool_use_with_memory` to accept multi-block user content (`user: str | list[ContentBlock]`)
- `app/responder/prompt.py` — `_build_user_message` returns a list of content blocks: EVIDENCE block (cached) + PRIOR_TURNS block + QUESTION block
- `app/responder/turn.py` — pass the new content-block shape
- `app/responder/tool_schemas.py` — add `cache_control` markers on tool definitions
- Other Claude callers (`intent.py`, `clarify.py`, `diagram_planner.py`, `suggestions.py`) don't change for now (they're cheap, don't loop)

Cache markers added (Anthropic SDK pattern):

```
system block:
  [{
    type: "text",
    text: <skill body + memory guidance>,
    cache_control: {"type": "ephemeral"}
  }]

tools array:
  [{
    name: "submit_response",
    input_schema: {...},
    cache_control: {"type": "ephemeral"}
  }]

user message content (new shape):
  [
    {type: "text", text: "EVIDENCE:\n<32K chars>", cache_control: ephemeral},  # cached
    {type: "text", text: "PRIOR_TURNS:\n<...>"},                                # uncached
    {type: "text", text: "QUESTION: <user question>"}                           # uncached
  ]
```

Cache prefix = system + tools + EVIDENCE block. Within a turn, all retries + memory-loop iterations share this prefix.

#### Cost math (Haiku 4.5 at $0.80/MTok input, $1.00/MTok cache write, $0.08/MTok cache read)

Typical diagram turn today:
- ~6,000 input tokens × 4 calls = 24,000 input tokens = $0.0192

Same turn with caching:
- 1 cache write: 6K × $1.00/MTok = $0.006
- 3 cache reads: 6K × $0.08/MTok × 3 = $0.0014
- Plus ~500 fresh tokens per call: 4 × 500 × $0.80/MTok = $0.0016
- Total: $0.0090 → ~53% reduction

Memory-loop turn (4 inner iterations):
- Today: 4 × $0.0096 = $0.038
- With caching: 1 write + 3 reads + 4 small volatile = $0.011 → ~71% reduction

#### Risk
Medium. Touches the LLM call boundary:
- ~6 test sites monkeypatch `claude.call_tool_use` — they need to handle either string or content-block input
- Anthropic SDK behaviour with cache_control on dynamic content needs verification
- Cache writes incur 25% premium — if hit rate < 30%, net cost can go up

Mitigation:
- Feature flag `PROMPT_CACHE_ENABLED=1` (default on; can disable instantly)
- Telemetry from Phase E shows actual cache hit rate
- Pre-test on 380 existing tests + small live-call test

#### Success criteria
- All 380 backend tests pass
- API responses include `cache_creation_input_tokens` / `cache_read_input_tokens` in `usage`
- Memory-loop test turn: iterations 2+ show `cache_read_input_tokens > 0`
- Per-turn cost (Phase E telemetry) drops by ≥ 40% on memory-loop turns

#### Rollback
Set `PROMPT_CACHE_ENABLED=0`. Falls back to old single-string user message. ~30 seconds.

#### Test strategy
- Update fake Claude client to accept new content-block shape AND legacy string shape
- New test: assert `cache_control` markers present in request payload
- Live integration test (gated, costs <$0.01): real Claude call, assert cache fields appear on second invocation

#### Effort
4 hours.

---

### Phase B — Prompt restructure for cache stability

**Goal:** maximize the prefix bytes that are identical across calls within a turn (and across turns within a session). Prerequisite for Phase A's caching to actually pay off.

#### Background

Anthropic's prompt cache works on literal prefix bytes. Two requests share a cache hit only if their prefixes (system + tools + initial user blocks) match byte-for-byte.

Today's user message order: PRIOR_TURNS → EVIDENCE → QUESTION. All three change every turn. Even within a single turn (where retries reuse the SAME `user_message`), the prefix matches — but ordering still matters for cross-turn caching potential.

#### Specifics

Reorder content blocks so most-stable comes first:

```
NEW order:
  Block 1 (cacheable, marked ephemeral):
    EVIDENCE:
      [chunks...]

  Block 2 (volatile, uncached):
    PRIOR_TURNS:
      Q: <history Q>
      A: <history A>

  Block 3 (volatile, uncached):
    QUESTION:
      <user question>
```

Why EVIDENCE first: within a single turn, EVIDENCE is constant across retries + memory-loop iterations. Putting it first + marking it cacheable means cache prefix = system + tools + EVIDENCE.

Cross-turn caching potential:
- System prompt + tools are SAME per skill → cached across turns within 5 min
- EVIDENCE differs per turn → no cross-turn EVIDENCE cache (expected)
- 2nd turn within 5 min on same skill saves ~$0.003 from system+tools cache hit

Files touched:
- `app/responder/prompt.py` — change content-block ordering, add cache markers
- `app/responder/turn.py` — wire the new shape (no logic change)

#### Risk
Low. Pure ordering change; semantics preserved.

#### Success criteria
- Same 380 tests pass
- Telemetry: turn-2 of a session (within 5 min) has `cache_read_input_tokens > 0` covering at least system+tools

#### Rollback
Revert ordering in `_build_user_message`. ~5 minutes.

#### Test strategy
- Snapshot test: assert exact ordering of content blocks for a known input
- Integration test (live, gated): two consecutive turns same skill, verify second has cache_read on system+tools

#### Effort
1 hour (depends on Phase A landing first).

---

### Phase E — Per-turn cost telemetry

**Goal:** make cost visible per turn so Phase A's caching savings + future regressions are observable.

#### Background

Today nothing tracks Claude API cost. Only signal is "I got billed $X this month from Anthropic" — too coarse to debug. Without per-turn metrics:
- Can't verify Phase A is actually working
- Can't identify expensive turns
- Can't measure impact of Phase C

#### Specifics

Extend dataclasses:

```
@dataclass
class CallResult:
    # existing
    tool_input:                  dict | None
    layer_used:                  str
    memory_loop_reason:          str | None
    # new
    input_tokens:                int
    output_tokens:               int
    cache_creation_input_tokens: int
    cache_read_input_tokens:     int
    claude_call_count:           int

@dataclass
class TurnResult:
    # existing
    # new
    total_input_tokens:    int
    total_output_tokens:   int
    total_cache_reads:     int
    total_cache_writes:    int
    claude_call_count:     int
    cost_estimate_usd:     float
```

New `cost_metrics` JSONB column on `session_queries`:
```
{
  "input_tokens": int,
  "output_tokens": int,
  "cache_creation_tokens": int,
  "cache_read_tokens": int,
  "cache_hit_rate": float,
  "claude_call_count": int,
  "intent_call_tokens": int,
  "main_call_tokens": int,
  "suggest_call_tokens": int,
  "diagram_planner_tokens": int,
  "cost_estimate_usd": float,
  "model": "claude-haiku-4-5-20251001"
}
```

Optional `metrics` SSE event before `done` — shows per-turn cost in dev mode (gated by `EMIT_METRICS_EVENT=1`).

Files touched:
- `app/claude/client.py` — capture and return `response.usage`
- `app/responder/call_pipeline.py` — extend `CallResult`
- `app/responder/guards.py` — extend `TurnResult`
- `app/responder/turn.py` — accumulate across all Claude calls
- `app/migrations.py` — add `cost_metrics JSONB` column
- `app/routers/query.py` — persist on turn finish
- New `app/responder/cost.py` — model price table
- (optional) `app/responder/events.py` — `metrics` event payload spec

Cost computation table:
```
MODEL_PRICES_USD_PER_MTOK = {
  "claude-haiku-4-5-20251001": {
    "input": 0.80, "output": 4.00,
    "cache_write": 1.00, "cache_read": 0.08,
  },
}
```

#### Risk
Low. Additive. Migration uses `IF NOT EXISTS`.

#### Success criteria
- Every turn writes `cost_metrics` with non-zero token counts
- `total_cache_reads` across a session shows Phase A is working
- `cost_estimate_usd` matches Anthropic billing within 5%

#### Rollback
Columns are additive; nothing breaks if writes stop. Set `EMIT_METRICS_EVENT=0` if SSE event causes frontend issues.

#### Test strategy
- Unit: known fake Claude response with usage fields → correct cost computation
- Migration test: `cost_metrics` column created on clean DB
- Manual: 5 turns, confirm `cost_metrics` populated correctly

#### Effort
3 hours.

---

### Phase C — Evidence packer tightening

**Goal:** stop sending 10 chunks when 3 would do. Reduce per-call cost (~30–50%) and noise without regressing quality.

#### Background

`_render_evidence` today:
- Pass 1: top-4 always (by RRF score)
- Pass 2: greedy pack remaining hits in RRF order, within 32K char budget

For owner-manual queries, evidence typically packs 10/10 (well under 32K char budget). Bottom 4–5 hits are usually weak signal that confuses Claude.

Concrete example (TIG question we analyzed):
- Hits #5, #8 (text chunks): ~2–3K chars each of mangled PDF text
- Hit #9 (page 6 grounding): not relevant
- Hit #10 (page 27 stick text): text-extraction noise (reversed sidebars)

Trimming these would cut prompt size by 30–50% with no quality loss.

#### Specifics

New packing rules:
```
Pass 1 (always include): top-3 by RRF score (was top-4)

Pass 2 (relevance-gated):
  Walk remaining hits in RRF order.
  Include only if:
    - rrf_score >= EVIDENCE_RELATIVE_THRESHOLD * top_score (default 0.5)
    - AND total chunks so far < EVIDENCE_MAX_CHUNKS (default 6)
    - AND total chars so far + this chunk fits in budget
```

Pseudocode:
```
1. Sort hits by rrf_score descending
2. always_include = hits[:3]
3. top_score = hits[0].rrf_score
4. cutoff = top_score * EVIDENCE_RELATIVE_THRESHOLD
5. for hit in hits[3:]:
     if len(packed) >= EVIDENCE_MAX_CHUNKS: break
     if hit.rrf_score < cutoff: skip; log "below_threshold"
     if char_budget exceeded: skip; log "budget"
     packed.append(hit)
6. return EvidencePack
```

For the TIG question concrete result:
- Top-3: hits 1, 2, 3 (rrf 0.0320, 0.0303, 0.0290)
- Threshold = 0.0320 × 0.5 = 0.0160
- Pass 2 candidates: hits 4–10 (scores 0.0284 down to 0.0164)
- Cap at 6 total → would include hits 4, 5, 6 (3 more)
- Total: 6 chunks instead of 10
- Tokens: ~3,228 → ~1,800 (~44% reduction)

Files touched:
- `app/responder/evidence.py` — add relevance threshold step
- `app/config.py` — add env vars
- `app/responder/__init__.py` — re-export updated EvidencePack

Extended EvidencePack:
```
@dataclass
class EvidencePack:
    block:                       str
    truncated:                   bool
    included_count:              int
    total_count:                 int
    dropped_pages:               list[int]
    dropped_below_threshold:     int        # new
    top_score:                   float      # new
    score_threshold_applied:     float      # new
```

#### Risk
Medium. Removing chunks could regress edge cases:
- Multi-step procedure spanning many sections
- Vocabulary mismatch causing weak ranking

Mitigation:
- Feature flag `EVIDENCE_PACKER_V2=1` (default OFF for week 1)
- Run regression on existing 380 tests + test fixtures
- Compare template-fallback rate before/after on dev traffic sample

#### Success criteria
- Tests pass with flag OFF (zero regression)
- With flag ON: per-turn evidence token count drops 30–50% on corpus
- Template-fallback rate doesn't increase materially (target: < 5% increase)
- TIG question: still gets correct answer (verified manually)

#### Rollback
`EVIDENCE_PACKER_V2=0` reverts to current behaviour. ~10 seconds.

#### Test strategy
- Unit: synthetic hits at known scores → assert correct chunks included/dropped at threshold boundaries
- Regression: existing tests with flag ON → expect zero failures
- A/B harness: log evidence shape difference (V1 vs V2) for same query; manual review of 20 sample turns

#### Effort
3 hours.

---

### Phase D — Pre-call token budget enforcement

**Goal:** never send a request that exceeds a per-turn token budget. Defensive backstop.

#### Background

Today nothing checks total input size before the Claude call. Pathological turn:
- Very long history (4 turns × 2K each = 8K)
- Maximum-budget evidence (~8K)
- Long system prompt (~1.5K)
- Tool schema (~1.2K)
- Question (~50)

Total ~19K tokens per Claude call. With memory loops, could push toward context-window concerns or rack up cost.

#### Specifics

Pre-flight check in `call_pipeline.py`:
```
def _enforce_budget(...):
    estimated = (
        _count_tokens(system_prompt) +
        _count_tokens(serialize(tool_schema)) +
        _count_tokens(evidence_block) +
        _count_tokens(history_block) +
        _count_tokens(question_block)
    )
    if estimated <= PER_TURN_INPUT_TOKEN_CAP:
        return
    
    # Trim history first (least valuable)
    if history_block:
        history_block = trim_history(history_block, target_size=...)
        log("trimmed_history", estimated, ...)
    
    estimated = recompute()
    if estimated <= PER_TURN_INPUT_TOKEN_CAP:
        return
    
    # Still over? Trim lowest-score evidence chunks
    evidence_pack = trim_evidence_to_budget(evidence_pack, target_size=...)
    log("trimmed_evidence", estimated, ...)
```

Token counting: cheap heuristic `len(text) // 4`.

Configuration:
- `PER_TURN_INPUT_TOKEN_CAP=10000` (default)
- `MIN_EVIDENCE_AFTER_TRIM=2000` — don't trim evidence below this; better to fail loud than ship a useless prompt

Pre-call cost prediction: emit `estimated_input_tokens` in `plan` SSE event so Phase E telemetry has it for comparison vs actual.

Files touched:
- `app/responder/call_pipeline.py` — `_enforce_budget` step
- `app/config.py` — add env vars
- `app/responder/events.py` — extend plan event payload spec

#### Risk
Low. Pure pre-flight check.

#### Success criteria
- No turn exceeds the cap (verifiable from Phase E telemetry)
- When trimming fires, logged with `trim_reason="history" | "evidence"` and `tokens_trimmed=<int>`
- Trim rate < 1% of turns at default cap

#### Rollback
Set `PER_TURN_INPUT_TOKEN_CAP=999999`. Disables trimming. ~10 seconds.

#### Test strategy
- Unit: synthetic over-budget input → verify trim fires + logs
- Unit: under-budget input → no-op
- Integration: turn at the cap → estimate vs actual usage match within 10%

#### Effort
2 hours.

---

### Phase G — Smarter conversation history packing

**Goal:** trim history aggressively while preserving multi-turn coherence.

#### Background

Today's `_build_user_message`:
```
for h in history[-4:]:
    parts.append(f"Q: {h['question']}")
    parts.append(f"A: {h['answer']}")
```

4 turns × ~1.5K tokens each = 6K tokens just for history. 30–60% of a typical prompt.

Most bulk is the answer body of older turns — full cited prose with `[1]`, `[2]` markers, sometimes 2K tokens per answer. The question is much smaller (50–100 tokens).

For coherence:
- Most-recent turn's answer matters (immediate follow-up: "and what about 140A?")
- Older turns' questions establish topical context
- Older turns' full answers rarely add value beyond a summary

#### Specifics

```
HISTORY_KEEP_RECENT_FULL = 1     # keep full Q+A for this many recent turns
HISTORY_KEEP_QUESTIONS_ONLY = 4  # max turns to include
HISTORY_ANSWER_MAX_CHARS = 2000  # cap individual answer length

def pack_history(history):
    if not history: return []
    parts = []
    history = history[-HISTORY_KEEP_QUESTIONS_ONLY:]
    
    for i, h in enumerate(history):
        is_recent = (i >= len(history) - HISTORY_KEEP_RECENT_FULL)
        parts.append(f"Q: {h['question']}")
        if is_recent:
            answer = h['answer'][:HISTORY_ANSWER_MAX_CHARS]
            parts.append(f"A: {answer}")
        else:
            parts.append(f"A: <previous answer>")
    return parts
```

Files touched:
- `app/responder/prompt.py` — history packing replaced
- `app/config.py` — add three constants

#### Risk
Low–medium. Multi-turn coherence regression on edge cases (e.g., turn 1 detailed spec, turn 5 references "as you said earlier"). Mitigation:
- Default `HISTORY_KEEP_RECENT_FULL=1`
- If complaints, increase to 2

#### Success criteria
- History token count drops 40–60% on multi-turn sessions
- Turn 2 immediate "and X?" follow-up still works
- No regression in existing tests

#### Rollback
`HISTORY_KEEP_RECENT_FULL=4` reverts to current behaviour. ~10 seconds.

#### Test strategy
- Unit: synthetic 5-turn history → assert correct truncation
- Manual: real 3-turn conversation, verify 3rd turn resolves back-reference

#### Effort
1 hour.

---

### Phase H — Coverage gate (pre-Claude)

**Goal:** before the expensive Claude call, decide whether retrieval is strong enough to support a confident answer. Set confidence cap early; skip Claude for `absent` coverage.

#### Background

Today the responder has only two coverage checks:
- `if not hits` → templated `_no_evidence_response` (zero-hit short-circuit)
- Phase C reroute → reroute artifact intents to `question` if required chunk types missing

But no signal for "we got hits, but retrieval is weak." A turn with top RRF score 0.005 (very weak) gets the same treatment as one with 0.040 (strong). The model returns whatever it can synthesize, often with high `confidence_band` — which becomes a quality signal Claude doesn't deserve.

#### Specifics

New module `app/responder/coverage.py`:
```
@dataclass
class EvidenceCoverage:
    strength:       Literal["strong", "moderate", "weak", "absent"]
    top_score:      float
    score_spread:   float        # top_score - median_score
    lexical_signal: bool         # any chunk has lexical_rank in top-5?
    has_required_chunk_types: bool
    reason:         str

def assess_coverage(
    hits: list[RetrievalResult],
    intent: str,
) -> EvidenceCoverage:
    ...
```

Strength rubric (calibrated from observed data):
```
absent:    no hits OR top_score < 0.010
weak:      top_score in [0.010, 0.020)  OR  fewer than 2 hits in top-10
moderate:  top_score in [0.020, 0.030)
strong:    top_score >= 0.030  AND  lexical_signal
           AND  (artifact_intent → has_required_chunk_types)
```

Thresholds come from observed data:
- TIG question top hit was 0.032 → strong ✓
- Typical "good" retrieval peaks at 0.025–0.040
- Weak retrieval (vocabulary mismatch) peaks at 0.008–0.015

Behavior coupling:

| Strength | Action |
|---|---|
| `strong` | Proceed normally; allow `confidence_band="high"` |
| `moderate` | Proceed; cap `confidence_band` at `"medium"` |
| `weak` | Proceed; cap at `"low"`; log warning for ops |
| `absent` | Skip Claude; emit `_no_evidence_response()` (existing path) |

The cap is enforced in Phase J — Phase H just produces the signal.

Files touched:
- New `app/responder/coverage.py`
- `app/responder/turn.py` — call after `_render_evidence`, before `_call_responder_with_retries`
- `app/responder/__init__.py` — re-export
- `app/responder/contract.py` — read coverage when computing final confidence cap

`evidence` SSE event extended:
```
{
  "chunks": ...,
  "pages": ...,
  "coverage": {
    "strength": "strong",
    "top_score": 0.032,
    "score_spread": 0.018,
    "reason": "high top score, lexical+semantic agreement"
  }
}
```

Explicit rejection: no "refine retrieval" loop in this phase. Adding a second retrieval pass requires:
- Concrete refinement strategy (HyDE? query expansion? semantic-only?)
- Latency cost (~150–300ms)
- Justification telemetry

Defer until Phase H telemetry shows weak-coverage rate > 10% sustained, then pick a refinement strategy based on observed failure modes.

#### Risk
Low. Pure heuristic, additive.

#### Success criteria
- Coverage emitted on every turn (in `evidence` event payload)
- `_no_evidence_response` fires on `absent`
- On `weak`/`moderate`, final `confidence_band` (Phase J) never higher than the cap
- Distribution of strength values visible via telemetry (target: ~40% strong, ~40% moderate, ~15% weak, ~5% absent)

#### Rollback
Set `COVERAGE_GATE_ENABLED=0`. Coverage still computed (telemetry continues) but caps don't apply. ~10 seconds.

#### Test strategy
- Unit: synthetic hits at each strength threshold → verify correct strength label
- Unit: artifact intent with no figure chunks → verify correct strength
- Integration: known weak-retrieval question → verify `weak` strength + `low` confidence cap

#### Effort
3 hours.

---

### Phase I — Grounding verifier (post-Claude)

**Goal:** after Claude returns, cheaply check whether the answer is grounded in the evidence. Set confidence + decide retry policy. Heuristic only — no extra Claude call.

#### Background

RAG systems hallucinate. Specifically, Claude on weak-evidence turns:
- Cites pages that aren't in the evidence
- States numerical values that don't appear verbatim in any chunk
- Synthesizes "plausible" answer text not actually supported

Today the system has zero post-Claude verification.

#### Specifics

Three checks, all heuristic, no LLM call:

**Check 1: Citation presence**
```
For each sentence in answer_text:
  if sentence contains any of {number+unit, model_name, page_reference}:
    look for [N] marker on this sentence or previous one
    if not present → uncited_claim_count += 1
```
Implementation:
- Sentence split: `re.split(r'(?<=[.!?])\s+', text)`
- Number+unit regex: `\d+(\.\d+)?\s*(A|amp|amps|V|volt|volts|ipm|°|%)`
- Citation marker regex: `\[\d+\]`

**Check 2: Citation validity**
```
For each [N] marker in answer_text:
  index N (1-based) into evidence_pack.included_chunks
  if N > len(included_chunks) → invalid_citation_count += 1
  if hit at index N has no relevant content → suspicious
```

**Check 3: Numeric anchor**
```
For each (number, unit) pair extracted from answer_text:
  search all included_chunks' text for the same (number, unit) substring
  if not found → unanchored_number_count += 1
```
Allowance: integer ≈ float (e.g. "200" matches "200.0"); strip leading zeros.

`GroundingResult` dataclass:
```
@dataclass
class GroundingResult:
    grounded:                    bool
    uncited_claim_count:         int
    invalid_citation_count:      int
    unanchored_number_count:     int
    reason:                      str
    confidence_cap:              str       # "high" | "medium" | "low"
```

Decision matrix:

| `uncited` | `invalid` | `unanchored` | Intent | Action |
|---|---|---|---|---|
| 0 | 0 | 0 | any | grounded=True, cap=high; proceed |
| 1 | 0 | 0 | text | grounded=False, cap=medium; proceed |
| 0 | ≥1 | any | any | grounded=False, cap=low; log + proceed |
| 0 | 0 | 1 | any | grounded=False, cap=medium; proceed |
| ≥2 | 0 | 0 | text | grounded=False, cap=low; proceed |
| ≥2 | 0 | 0 | artifact | grounded=False, cap=low; trigger 1× retry with grounding hint; if still fails → degrade to template |
| any | any | ≥2 | any | grounded=False, cap=low; log; proceed |

Retry hint (artifact intent only, when grounding fails badly):
```
"IMPORTANT: your previous answer cited pages/numbers not present in the evidence.
 Re-emit the answer using ONLY values that appear verbatim in the evidence chunks above.
 Do not invent part numbers, voltages, or specifications."
```

Files touched:
- New `app/responder/grounding.py` — pure functions for the three checks + verifier
- `app/responder/turn.py` — call after `_parse_response`
- `app/responder/contract.py` — extend `_apply_strict_artifact_contract` with grounding-driven decisions
- `app/responder/__init__.py` — re-export
- Persist `grounding_metrics` JSONB to `session_queries`

Shadow-mode strategy:
- Phase 1 (week 1): compute + log grounding result; do NOT cap confidence based on it
- Phase 2 (week 2): cap confidence based on grounding (Phase J reads it)
- Phase 3 (week 3, optional): trigger artifact retry on bad grounding

Explicit rejection: no LLM-graded grounding verifier:
- Doubles per-turn cost
- Self-grading unreliable (Claude tends to say "yes this is grounded" even when not)
- The 3 heuristic checks catch high-frequency failure modes at zero LLM cost

#### Risk
Medium. False positives:
- Paraphrased numbers ("around 200A" vs evidence "200 A") → unanchored
- Generally true claims without explicit citation
- Citation references collapsed in answer text ("[1, 2]" parsing)

Mitigation:
- Shadow mode for week 1
- Tune thresholds based on observed false-positive rate
- Feature flag `GROUNDING_VERIFIER_ENABLED=1` (defaults to shadow mode)

#### Success criteria
- Grounding result computed on every turn
- Shadow telemetry: `ungrounded_rate < 30%` (target)
- Of flagged-ungrounded turns, manual review shows ≥ 70% are genuinely problematic
- Once promoted: `confidence_band="high"` rate drops; user-perceived confidence becomes more honest

#### Rollback
Set `GROUNDING_VERIFIER_ENABLED=0`. Or stay in shadow mode indefinitely.

#### Test strategy
- Unit: synthetic answer with correct citations → grounded
- Unit: answer with `[5]` when only 3 chunks → invalid_citation flagged
- Unit: answer mentions "230 A" not in any chunk → unanchored flagged
- Integration: manual review of 30 production-like turns, label each, compare to verifier output

#### Effort
4 hours.

---

### Phase J — Confidence calibration + observability

**Goal:** combine the three independent confidence signals (Claude's claim, coverage cap, grounding cap) into one deterministic, reproducible final value. Make confidence honest.

#### Background

Today `confidence_band` is whatever Claude returns. With Phases H + I we have three signals:
1. `confidence_claimed_by_model`
2. `confidence_capped_by_coverage` (Phase H)
3. `confidence_capped_by_grounding` (Phase I)

These need to be combined deterministically.

#### Specifics

Confidence is the MIN of the three signals (with high > medium > low ordering):
```
final_confidence = min_band(
    confidence_claimed_by_model,
    confidence_capped_by_coverage,
    confidence_capped_by_grounding
)

def min_band(a, b, c):
    rank = {"low": 0, "medium": 1, "high": 2}
    return min((a, b, c), key=lambda x: rank[x])
```

Track which signal forced the cap (for debugging):
```
if final == claimed → "model"
elif final == coverage_cap → "coverage"
elif final == grounding_cap → "grounding"
else → "tied"
```

Persisted fields in `session_queries.confidence_metrics` (new JSONB column):
```
{
  "claimed":            "high",
  "coverage_cap":       "medium",
  "grounding_cap":      "high",
  "final":              "medium",
  "downgrade_reason":   "coverage"
}
```

Frontend treatment:
- Display the FINAL confidence as before
- Dev mode: tooltip with breakdown
- Optional UI banner: "Lower confidence — retrieval was weak" or "...— some claims weren't fully grounded"

Files touched:
- `app/responder/contract.py` — `_compute_final_confidence` step
- `app/responder/guards.py` — extend `TurnResult` with four confidence fields
- `app/responder/turn.py` — wire it
- `app/migrations.py` — add `confidence_metrics JSONB` column
- `app/routers/query.py` — persist
- (frontend, separate) — display logic

#### Risk
Low. Pure aggregation logic. Confidence shifts toward `low` more often (more honest, but might be unsettling for users used to high-confidence answers).

Mitigation:
- Phase 1: log shifted confidence without changing answer event (shadow)
- Phase 2: apply final confidence to answer event (active)

#### Success criteria
- `confidence_final` reproducible from inputs (no black-box LLM-only signal)
- Distribution shifts: `high` rate drops 20–40% (was over-claimed), `medium` rises, `low` rises modestly
- Dev tooltip shows breakdown correctly

#### Rollback
Set `CONFIDENCE_CALIBRATION_ENABLED=0`. The three signals still get logged; final confidence reverts to Claude's claim. ~10 seconds.

#### Test strategy
- Unit: each combination of (claimed, coverage_cap, grounding_cap) → assert correct min + correct downgrade_reason
- Integration: synthetic strong-coverage + grounded turn → confidence stays at Claude's claim
- Integration: synthetic weak-coverage turn → confidence capped at low regardless of Claude's claim

#### Effort
2 hours.

---

## 3. Cross-cutting concerns

### 3.1 Feature flags introduced

| Flag | Default | Effect |
|---|---|---|
| `PROMPT_CACHE_ENABLED` | `1` | Phase A — Anthropic cache markers on/off |
| `EMIT_METRICS_EVENT` | `0` | Phase E — emit `metrics` SSE event in dev |
| `EVIDENCE_PACKER_V2` | `0` | Phase C — relevance-threshold packing on/off |
| `EVIDENCE_RELATIVE_THRESHOLD` | `0.5` | Phase C — relative-score cutoff for Pass 2 |
| `EVIDENCE_MAX_CHUNKS` | `6` | Phase C — hard cap (was 10) |
| `PER_TURN_INPUT_TOKEN_CAP` | `10000` | Phase D — token ceiling per Claude call |
| `MIN_EVIDENCE_AFTER_TRIM` | `2000` | Phase D — don't trim below this |
| `HISTORY_KEEP_RECENT_FULL` | `1` | Phase G — turns kept with full Q+A |
| `HISTORY_KEEP_QUESTIONS_ONLY` | `4` | Phase G — total turns to include |
| `HISTORY_ANSWER_MAX_CHARS` | `2000` | Phase G — cap each kept answer |
| `COVERAGE_GATE_ENABLED` | `1` | Phase H — coverage signal applies to confidence |
| `COVERAGE_STRONG_THRESHOLD` | `0.030` | Phase H — top-score for "strong" |
| `COVERAGE_MODERATE_THRESHOLD` | `0.020` | Phase H — top-score for "moderate" |
| `GROUNDING_VERIFIER_ENABLED` | `0` (week 1) → `1` (week 2) | Phase I — grounding signal applies |
| `GROUNDING_RETRY_ON_ARTIFACT_FAILURE` | `0` (defer to week 3) | Phase I — extra Claude retry on bad grounding |
| `CONFIDENCE_CALIBRATION_ENABLED` | `1` | Phase J — combined-signal final confidence |

### 3.2 New database columns

```sql
ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS cost_metrics       JSONB DEFAULT NULL;
ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS coverage_metrics   JSONB DEFAULT NULL;
ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS grounding_metrics  JSONB DEFAULT NULL;
ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS confidence_metrics JSONB DEFAULT NULL;
```

All idempotent ALTER statements added to `app/migrations.py`. Run on every startup (existing pattern).

### 3.3 New SSE event payloads

Extended `evidence` event:
```
{
  ...,  # existing fields
  "coverage": {"strength":..., "top_score":..., ...}   # Phase H
}
```

Extended `token` / `artifact` events:
```
{
  ...,
  "confidence_band": "<final>",            # always
  "confidence_breakdown": {                 # only when EMIT_METRICS_EVENT=1
    "claimed":..., "coverage_cap":..., "grounding_cap":..., "downgrade_reason":...
  },
  "grounding": {                            # only when EMIT_METRICS_EVENT=1
    "grounded":..., "reason":...
  }
}
```

Optional new `metrics` event before `done` (gated):
```
{"type":"metrics", "payload":{"input_tokens":..., "cost_usd":..., ...}}
```

### 3.4 Test infrastructure changes

- Update fake Claude client (`tests/conftest.py` or per-test fakes) to:
  - Accept either string user content OR list of content blocks
  - Return synthetic `usage` data including cache fields
- Add fixtures for known-coverage-strength scenarios
- Add fixtures for known-grounding scenarios

### 3.5 Telemetry dashboards (operational, not in this plan)

Build externally based on `cost_metrics` + `coverage_metrics` + `grounding_metrics`:
- Per-day cost by intent
- Cache hit rate over time
- Coverage strength distribution
- Grounding pass rate
- Confidence distribution before/after calibration

---

## 4. Phase dependencies + execution sequence

```
                               Phase F
                          (drift fix, isolated)
                                  │
                                  ▼
                     ┌─── Phase A (caching) ───┐
                     │                         │
                     ▼                         ▼
         Phase B (prompt restructure)    Phase E (telemetry)
                     │                         │
                     │     ┌───────────────────┘
                     │     │ (telemetry visible)
                     ▼     ▼
               Phase C (evidence tightening)
                           │
                           ▼
               Phase D (token budget cap)
                           │
                           ▼
               Phase G (history trimming)
                           │
                           ▼
               Phase H (coverage gate, shadow)
                           │
                           ▼
               Phase I (grounding verifier, shadow)
                           │
                           ▼
               Phase J (confidence calibration)
                           │
                           ▼
               Promote H + I from shadow to active
```

### Recommended weekly schedule

**Week 1 — cost + visibility (~9h)**
- Day 1: F (30m) → A (4h)
- Day 2: B (1h) → E (3h)
- Milestone: cost + throughput shipped, telemetry visible. Verify Phase A delivers ≥40% cost reduction on memory-loop turns.

**Week 2 — quality signals in shadow mode (~7h)**
- Day 3: C (3h, behind flag) → D (2h)
- Day 4: G (1h) → H (3h shadow mode)
- Milestone: smaller prompts; first quality signal observable. Tune coverage thresholds based on telemetry.

**Week 3 — promote + finalize (~8h)**
- Day 5: I (4h shadow mode)
- Day 6: J (2h) → promote H + I from shadow → active (set flags) → final integration test
- Milestone: full v5 plan landed. Confidence is calibrated. Per-turn cost + quality metrics visible per turn.

---

## 5. Consolidated risk register

| Phase | Risk | Severity | Mitigation |
|---|---|---|---|
| F | Trivial — string typo in dispatch map | Low | Startup assertion; tests |
| A | Test fakes don't handle new content-block shape | Medium | Update fakes first; run full suite before merge |
| A | Cache write premium (25%) hurts cold turns | Low | Telemetry monitors hit rate; tune if low |
| B | Reordering shifts Claude attention pattern | Low | Snapshot tests; quality regression review |
| E | Migration failure | Low | `IF NOT EXISTS` clauses; tested on dev DB first |
| C | Trimming evidence regresses some queries | Medium | Feature flag; A/B harness; week-1 shadow run |
| D | Trim too aggressive | Low | Generous default cap; min_evidence floor |
| G | Multi-turn coherence regression | Low–Medium | Default keeps 1 most-recent full; manual test on follow-ups |
| H | Coverage thresholds wrong for your corpus | Medium | Shadow mode for 1 week; tune from observed distribution |
| I | False-positive grounding flags | Medium | Shadow mode; manual review of flagged turns |
| J | High-confidence rate drops noticeably | Low | Expected behaviour (was over-claimed); communicate to users via UI hint |

---

## 6. Out of scope (explicit non-goals)

| Item | Why excluded |
|---|---|
| Vision attach (image content blocks to Claude) | Separate plan; composes on top of Phase A's cache infrastructure (image blocks get the same `cache_control` treatment) |
| Image-as-fallback artifact (figure crop served as image when SVG fails) | Belongs in vision-attach plan |
| Refine-retrieval loop | Undefined recovery strategy; defer until Phase H telemetry shows weak-coverage rate is high enough to justify |
| LLM-graded grounding verifier | Doubles per-turn cost; self-grading unreliable; heuristic Phase I is ~80% as good for ~0% extra cost |
| Replace template fallback | Template is the "never silence" guarantee; reduce how often it fires (Phases A+B+C+H), don't remove it |
| Pipeline / Stage class refactor | Wrong shape for branching workflows with retries; rejected in earlier round |
| `app/core/` wrapper folder | Path-depth tax; rejected in earlier round |
| Per-day cost budget tracker | Defer until Phase E telemetry shows daily cost is actually a concern at production volume — build the meter before the throttle |
| Query expansion / HyDE | Could become a "refine retrieval" strategy later; out of scope here |
| Multi-document retrieval (cross-document RAG) | Not asked for; current behaviour is single-document |
| Embedding model upgrade (BGE-M3 → newer) | Separate evaluation; current quality is acceptable |

---

## 7. Decision points (priority order)

1. **Execute the full plan (~24h, 3 weeks part-time), or just Week 1 (~9h, the cost+telemetry refactor)?**
   - Week 1 alone delivers ~50% cost cut + visibility — biggest single ROI.
   - Full plan adds correctness/behavior pillars; needed if quality is currently a real complaint.

2. **Phase A — feature flag default?**
   - Recommend `PROMPT_CACHE_ENABLED=1` (default on) — caching is upside-only assuming cache hit rate > 30%.
   - Kill switch always available.

3. **Phase C (evidence tightening) — feature flag default?**
   - Recommend default OFF for week 1; promote to ON after week-2 A/B confirms no quality regression.

4. **Phases H + I — shadow mode for how long?**
   - Recommend 1 week each. Less if telemetry looks clean immediately; more if false-positive rate is high.

5. **Phase I retry-on-artifact-failure — week 3 or defer indefinitely?**
   - Recommend defer until week 4+ data shows the retry actually improves outcomes. Adds 1 Claude call per failed-grounding artifact turn.

6. **Persist `cost_metrics` + `quality_metrics` to `session_queries`?**
   - Recommend yes — small storage cost, high ops value. Deletable later if not needed.

7. **Frontend dev-mode tooltip showing confidence breakdown — build it now or later?**
   - Recommend later. Backend writes the data; frontend can pick it up when needed.

---

## 8. Single-line summary

Wire prompt caching, restructure prompt for stable prefix, tighten evidence packing, add cheap heuristic coverage + grounding gates that calibrate confidence — without adding any Claude calls beyond what the system already makes — and surface per-turn metrics so the savings + quality signals are visible.

---

## Appendix — Honest evaluation of what this plan does and doesn't do

This plan was synthesised through 5 rounds of critique. Some items were promoted (cache wiring, grounding heuristics, drift bug). Some were rejected (Stage classes, `app/core/` wrapper, LLM-graded verifier, "remove the template fallback"). Documenting the rejections matters because they will likely be re-suggested:

| Re-suggested item | Status | Why rejected |
|---|---|---|
| Wrap subsystems under `app/systems/` or `app/core/` | Rejected | Path-depth tax with no information gain |
| Convert `answer_turn` to `TurnEngine` + `Stage` classes | Rejected | Wrong shape for branching workflows; same coupling as `_ParsedResponse` carries today, more ceremony, no second pipeline to compose |
| Move SVG/Mermaid normalisers to `app/utils/` | Rejected | They are 478 + 583-line security-critical core systems on the LLM output path, not utilities |
| Hard rule "no file > 300 lines" | Rejected | Files split when they have ≥2 responsibilities, not at line N |
| Generic engine/planner/executor/verifier/formatter split | Rejected | Template names not matching what's actually in the code |
| LLM-graded grounding verifier (ask Claude to grade itself) | Rejected | Doubles cost + self-grading unreliable; Phase I heuristics catch the high-frequency failures at 0% extra cost |
| Remove the template fallback ("hides the real issue") | Rejected | Template is the "never silence" guarantee; reduce how often it fires, don't remove it |
| Refine-retrieval loop without a defined refinement strategy | Deferred | Empty branch without a concrete strategy; revisit when telemetry justifies |
| Per-day cost budget tracker | Deferred | Build the meter (Phase E) before the throttle |

The plan's commitment: every recommendation must trace to an observable problem in the actual code, not to a generic "best practice" pattern.

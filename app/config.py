import os
from pathlib import Path

# ── Load .env file manually (no external dependency) ─────────────────────────
_ENV_FILE = Path(__file__).parent.parent / ".env"
if _ENV_FILE.exists():
    for _line in _ENV_FILE.read_text().splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _key, _, _val = _line.partition("=")
            # Set from .env if env var is missing or empty (non-empty env var wins)
            _k = _key.strip()
            if not os.environ.get(_k):
                os.environ[_k] = _val.strip()

# ── Base paths ────────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent
STORAGE_ROOT = BASE_DIR / "storage"
DOCUMENTS_DIR = STORAGE_ROOT / "documents"

# ── API keys ──────────────────────────────────────────────────────────────────
ANTHROPIC_API_KEY: str = os.environ.get("ANTHROPIC_API_KEY", "")

# ── Public-boundary auth + CORS ───────────────────────────────────────────────
# When API_KEY_SECRET is set, every non-/api/health request must carry
# X-API-Key: <value>. Unset = dev mode (auth disabled).
API_KEY_SECRET: str | None = os.environ.get("API_KEY_SECRET") or None

# Comma-separated CORS allow-list. Defaults cover localhost:3000.
ALLOWED_ORIGINS: list[str] = [
    o.strip()
    for o in os.environ.get(
        "ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
    ).split(",")
    if o.strip()
]

# Single source of truth for the Claude model id used by the responder
# and the ingestion page-structurer.  Override per-deploy by setting
# ``ANTHROPIC_MODEL`` in the env; default is the dated Haiku 4.5
# variant which is stable across accounts that have Haiku 4.5 enabled.
ANTHROPIC_MODEL: str = os.environ.get(
    "ANTHROPIC_MODEL", "claude-haiku-4-5-20251001"
)

# ── PostgreSQL ────────────────────────────────────────────────────────────────
DATABASE_URL: str = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:postgres@localhost:5432/prox",
)

# ── Redis ─────────────────────────────────────────────────────────────────────
REDIS_URL: str = os.environ.get("REDIS_URL", "redis://localhost:6379")

# ── Weaviate ──────────────────────────────────────────────────────────────────
WEAVIATE_URL: str = os.environ.get("WEAVIATE_URL", "http://localhost:8080")
WEAVIATE_COLLECTION: str = os.environ.get("WEAVIATE_COLLECTION", "Chunks")

# ── Search backend label (displayed in health UI) ─────────────────────────────
SEARCH_BACKEND: str = "weaviate"

# ── Retrieval v2 feature flags (Phase 1 of agent refactor) ────────────────────
# Toggle new retrieval behavior without removing the legacy path.  Each flag
# defaults to False so existing deployments are untouched until explicitly
# opted in via env var.  See docs/agent-refactor-plan.md §5 and §12.


def _env_bool(key: str, default: bool = False) -> bool:
    raw = os.environ.get(key)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(key: str, default: int) -> int:
    raw = os.environ.get(key)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


# Master switch for the v2 retrieval pipeline (expansion + rerank).
# When False, hybrid.retrieve() behaves exactly as before.
RETRIEVAL_V2_ENABLED: bool = _env_bool("RETRIEVAL_V2_ENABLED", default=False)

# Query expansion controls.
EXPANSION_ENABLED: bool = _env_bool("EXPANSION_ENABLED", default=False)
EXPANSION_MAX: int = _env_int("EXPANSION_MAX", default=4)  # includes the original

# Cross-encoder rerank controls.
RERANK_ENABLED: bool = _env_bool("RERANK_ENABLED", default=False)
RERANK_TOP_N: int = _env_int("RERANK_TOP_N", default=20)

# ── Deterministic data-layer flag (Phase 2 of agent refactor) ────────────────
# When True, the answerer runs the tool-based pre-step before calling Claude.
# See docs/agent-refactor-plan.md §6 and §12 Phase 2.
DATA_LAYER_ENABLED: bool = _env_bool("DATA_LAYER_ENABLED", default=False)

# ── Agent orchestrator (Phase 3 of agent refactor) ───────────────────────────
# Master switch for the Plan → Retrieve → Respond loop.  When False, sessions.py
# runs the legacy answerer path unchanged.  See docs/agent-refactor-plan.md §§2,
# 12 Phase 3.
#
# Mode semantics:
#   shadow   — Planner runs and logs its Plan alongside the legacy path; legacy
#              answer is still served.  Zero user-visible change.
#   enforce  — Orchestrator's Response replaces the legacy answer when the
#              Planner's confidence is >= AGENT_ENFORCE_MIN_CONFIDENCE; otherwise
#              legacy is served.  Safe default during rollout.
AGENT_ORCHESTRATOR_ENABLED: bool = _env_bool("AGENT_ORCHESTRATOR_ENABLED", default=False)
AGENT_ORCHESTRATOR_MODE: str = os.environ.get("AGENT_ORCHESTRATOR_MODE", "shadow").strip().lower()
# Minimum Planner confidence to accept the orchestrator's answer in enforce mode.
AGENT_ENFORCE_MIN_CONFIDENCE: float = float(os.environ.get("AGENT_ENFORCE_MIN_CONFIDENCE", "0.6"))

# ── Verifier + caches + circuit breaker (Phase 4 of agent refactor) ──────────
# See docs/agent-refactor-plan.md §§7.3, 8, 9.
#
# Verifier
VERIFIER_ENABLED:    bool = _env_bool("VERIFIER_ENABLED", default=False)
VERIFIER_TIMEOUT_MS: int  = _env_int("VERIFIER_TIMEOUT_MS", default=500)
VERIFIER_MAX_REDOS:  int  = _env_int("VERIFIER_MAX_REDOS", default=1)
# When the Verifier has to fall back (timeout / unavailable), downgrade the
# Response's confidence_band to this value.
VERIFIER_UNAVAILABLE_CONFIDENCE: str = os.environ.get(
    "VERIFIER_UNAVAILABLE_CONFIDENCE", "low"
).strip().lower()

# Caches
AGENT_CACHE_ENABLED:  bool = _env_bool("AGENT_CACHE_ENABLED", default=False)
CACHE_INTENT_TTL:     int  = _env_int("CACHE_INTENT_TTL",    default=3600)    # 1 h
CACHE_RETRIEVAL_TTL:  int  = _env_int("CACHE_RETRIEVAL_TTL",  default=300)    # 5 min
CACHE_RERANK_TTL:     int  = _env_int("CACHE_RERANK_TTL",     default=900)    # 15 min
CACHE_VERDICT_TTL:    int  = _env_int("CACHE_VERDICT_TTL",    default=86400)  # 24 h

# Circuit breaker (§8.3)
CIRCUIT_BREAKER_ENABLED:     bool = _env_bool("CIRCUIT_BREAKER_ENABLED", default=True)
CIRCUIT_BREAKER_BLOCKS:      int  = _env_int("CIRCUIT_BREAKER_BLOCKS",  default=3)
CIRCUIT_BREAKER_WINDOW_SEC:  int  = _env_int("CIRCUIT_BREAKER_WINDOW_SEC", default=600)  # 10 min

# Degradation policy (§9.4) — stage-level soft cap ratio. Stages that
# exceed stage_budget * this factor trigger a graceful downgrade.
DEGRADE_FACTOR: float = float(os.environ.get("DEGRADE_FACTOR", "1.5"))

# Phase W (v1 Phase A) — per-turn structured trace.
# One JSON line per turn, appended to TURN_TRACE_PATH.  Off in tests
# unless enabled.  The orchestrator still emits even when the path
# is unwritable (logged to the "turn.trace" logger at INFO) so CI
# containers without a writable cwd don't block.
TURN_TRACE_ENABLED: bool = _env_bool("TURN_TRACE_ENABLED", default=True)
TURN_TRACE_PATH: str = os.environ.get(
    "TURN_TRACE_PATH",
    str(BASE_DIR.parent / "logs" / "turn_trace.jsonl"),
)

# Phase Y — session memory layer.  All flags default OFF so the base
# install exhibits zero behaviour change vs Phase X.  Rollout flips
# each flag independently (see docs/web-refactor-plan-v4.md §17.8).
#
#   SESSION_MEMORY_READ_ENABLED  — Y-3: orchestrator reads memory at
#       step 0 of run_turn and propagates it into the planner.
#   SESSION_MEMORY_WRITE_ENABLED — Y-7: orchestrator writes memory
#       after verifier ACCEPT.
#   SESSION_MEMORY_CLAUDE_TOOL_ENABLED — Y-9: reasoner exposes the
#       memory tool to Claude for discretionary read/write.
#   SESSION_MEMORY_PREFERENCES_ENABLED — Y-10: user_context
#       preferences drive clarification pre-fill.
#   SESSION_MEMORY_READ_BUDGET_MS — soft deadline for the Y-3 read;
#       exceeding logs a degradation warning.
#   SESSION_MEMORY_WRITE_BUDGET_MS — soft deadline for the Y-7 write;
#       exceeding swallows the error so the turn never fails.
#   SESSION_MEMORY_TTL_DAYS — retention window for the memory_retention
#       background job (Y-12).
SESSION_MEMORY_READ_ENABLED:  bool = _env_bool("SESSION_MEMORY_READ_ENABLED",  default=False)
SESSION_MEMORY_WRITE_ENABLED: bool = _env_bool("SESSION_MEMORY_WRITE_ENABLED", default=False)
SESSION_MEMORY_CLAUDE_TOOL_ENABLED: bool = _env_bool("SESSION_MEMORY_CLAUDE_TOOL_ENABLED", default=False)
SESSION_MEMORY_PREFERENCES_ENABLED: bool = _env_bool("SESSION_MEMORY_PREFERENCES_ENABLED", default=False)
SESSION_MEMORY_READ_BUDGET_MS:  int = _env_int("SESSION_MEMORY_READ_BUDGET_MS",  default=50)
SESSION_MEMORY_WRITE_BUDGET_MS: int = _env_int("SESSION_MEMORY_WRITE_BUDGET_MS", default=100)
SESSION_MEMORY_TTL_DAYS: int = _env_int("SESSION_MEMORY_TTL_DAYS", default=30)

# ── Phase Z — task-specific diagram skills (connection / setup / technique) ──
# Skill flags (route each rule on or off, independent rollout):
DIAGRAM_CONNECTION_ENABLED:   bool = _env_bool("DIAGRAM_CONNECTION_ENABLED",   default=False)
DIAGRAM_SETUP_STEPS_ENABLED:  bool = _env_bool("DIAGRAM_SETUP_STEPS_ENABLED",  default=False)
DIAGRAM_TECHNIQUE_ENABLED:    bool = _env_bool("DIAGRAM_TECHNIQUE_ENABLED",    default=False)
# Reliability-layer flags (each gates a verifier / responder seam):
DIAGRAM_SPEC_VALIDATION_ENABLED:   bool = _env_bool("DIAGRAM_SPEC_VALIDATION_ENABLED",   default=False)
DIAGRAM_SEMANTIC_VERIFIER_ENABLED: bool = _env_bool("DIAGRAM_SEMANTIC_VERIFIER_ENABLED", default=False)
DIAGRAM_TARGETED_RETRY_ENABLED:    bool = _env_bool("DIAGRAM_TARGETED_RETRY_ENABLED",    default=False)
# Confidence bands — responder render-ladder thresholds.
DIAGRAM_SPEC_CONFIDENCE_MIN:       float = float(os.environ.get("DIAGRAM_SPEC_CONFIDENCE_MIN", 0.7))
DIAGRAM_SPEC_CONFIDENCE_DEGRADED:  float = float(os.environ.get("DIAGRAM_SPEC_CONFIDENCE_DEGRADED", 0.4))


def ensure_storage_dirs() -> None:
    """Create storage directories on startup if they do not exist."""
    DOCUMENTS_DIR.mkdir(parents=True, exist_ok=True)

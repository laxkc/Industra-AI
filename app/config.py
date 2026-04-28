import os
from pathlib import Path

_ENV_FILE = Path(__file__).parent.parent / ".env"
if _ENV_FILE.exists():
    for _line in _ENV_FILE.read_text().splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _key, _, _val = _line.partition("=")
            _k = _key.strip()
            if not os.environ.get(_k):
                os.environ[_k] = _val.strip()

BASE_DIR = Path(__file__).parent
REPO_ROOT = BASE_DIR.parent
STORAGE_ROOT = REPO_ROOT / "storage"
DOCUMENTS_DIR = STORAGE_ROOT / "documents"

ANTHROPIC_API_KEY: str = os.environ.get("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL: str = os.environ.get(
    "ANTHROPIC_MODEL", "claude-haiku-4-5-20251001"
)

# Concurrent Claude vision calls during the structure phase.
# Default 2 keeps a 48-page ingest within Haiku Tier 1's ITPM bucket
# (50K input tokens/min).  Bump when you upgrade tier or verify
# headroom on larger docs.
INGEST_MAX_WORKERS: int = int(os.environ.get("INGEST_MAX_WORKERS", "2"))

# When set, every non-/api/health request must carry X-API-Key.
# Unset in dev → auth disabled.
API_KEY_SECRET: str | None = os.environ.get("API_KEY_SECRET") or None

ALLOWED_ORIGINS: list[str] = [
    o.strip()
    for o in os.environ.get(
        "ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
    ).split(",")
    if o.strip()
]

DATABASE_URL: str = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:postgres@localhost:5432/prox",
)
REDIS_URL: str = os.environ.get("REDIS_URL", "redis://localhost:6379")
WEAVIATE_URL: str = os.environ.get("WEAVIATE_URL", "http://localhost:8080")
WEAVIATE_COLLECTION: str = os.environ.get("WEAVIATE_COLLECTION", "Chunks")
SEARCH_BACKEND: str = "weaviate"

TURN_TRACE_ENABLED: bool = True
TURN_TRACE_PATH: str = str(BASE_DIR.parent / "logs" / "turn_trace.jsonl")


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip() not in ("", "0", "false", "False", "no", "No")


# Append safety notes to setup + troubleshooting turns from
# safety-tagged retrieval chunks.  Default on.
SAFETY_OVERLAY_ENABLED: bool = _env_bool("SAFETY_OVERLAY_ENABLED", default=True)

# Ranked-list intent detection with diagram tie-break.  Default off.
INTENT_V2_ENABLED: bool = _env_bool("INTENT_V2_ENABLED", default=False)
INTENT_V2_TIEBREAK_THRESHOLD: float = float(
    os.environ.get("INTENT_V2_TIEBREAK_THRESHOLD", "0.6")
)

# Diagram planner — extra Claude call before generate_diagram that
# emits views / components / layout.  Default off.
DIAGRAM_PLANNER_ENABLED: bool = _env_bool("DIAGRAM_PLANNER_ENABLED", default=False)

# Backend repair of malformed LLM-emitted SVG (preprocess → strict XML
# parse → HTML-lenient fallback → structural gate → allow-list scrub).
# When unrecoverable, responder's widen-retry fires with an XML-escape
# hint.  Default off.
SVG_NORMALISER_ENABLED: bool = _env_bool("SVG_NORMALISER_ENABLED", default=False)

# Backend repair of malformed LLM-emitted Mermaid.  Sister flag to
# SVG_NORMALISER_ENABLED — same retry-with-hint pattern, different
# tiers.  Default off.
MERMAID_NORMALISER_ENABLED: bool = _env_bool("MERMAID_NORMALISER_ENABLED", default=False)

# Master kill switch — when ON, the responder's primary Claude call
# registers the ``memory_20250818`` tool and runs in tool-loop mode so
# Claude can ``view`` / ``create`` / ``str_replace`` etc. against a
# per-session ``storage/memories/<session_id>/`` directory.  When OFF,
# behaviour is identical to pre-memory-tool (single-shot tool_use).
MEMORY_TOOL_ENABLED: bool = _env_bool("MEMORY_TOOL_ENABLED", default=False)

# Sub-flags for finer-grained control without flipping the master.
# READ governs whether the tool is registered at all (Claude can ``view``);
# WRITE governs whether create/str_replace/insert/delete/rename succeed.
SESSION_MEMORY_READ_ENABLED: bool = _env_bool("SESSION_MEMORY_READ_ENABLED", default=True)
SESSION_MEMORY_WRITE_ENABLED: bool = _env_bool("SESSION_MEMORY_WRITE_ENABLED", default=True)

# Storage location.  Per-session subdirectory is created on first write.
MEMORIES_DIR = STORAGE_ROOT / "memories"

# Anthropic prompt caching.  When ON, the responder marks system + tool
# schema + the EVIDENCE block of the user message with cache_control:
# ephemeral so retries + memory-loop iterations within a 5-minute window
# read from cache instead of paying full input price each time.  Net
# savings: 50-70% on multi-call turns.  Default ON; flip OFF to roll
# back instantly if the SDK / billing shows unexpected behaviour.
PROMPT_CACHE_ENABLED: bool = _env_bool("PROMPT_CACHE_ENABLED", default=True)

# Phase C — relevance-aware evidence packer.  Default OFF for week-1
# rollout: the V1 packer (top-4 always + greedy fill within 32K chars)
# stays in charge until the V2 path is A/B-validated against the
# template-fallback rate.  When ON, the packer drops chunks below
# EVIDENCE_RELATIVE_THRESHOLD * top_score and caps the total at
# EVIDENCE_MAX_CHUNKS to reduce noise + per-call cost.
EVIDENCE_PACKER_V2: bool = _env_bool("EVIDENCE_PACKER_V2", default=False)
EVIDENCE_RELATIVE_THRESHOLD: float = float(
    os.environ.get("EVIDENCE_RELATIVE_THRESHOLD", "0.5")
)
EVIDENCE_MAX_CHUNKS: int = int(os.environ.get("EVIDENCE_MAX_CHUNKS", "6"))

# Phase D — pre-call token budget enforcement.  Runs in call_pipeline
# right before the primary Claude call.  Estimates total input tokens
# (system + tool + evidence + history + question) using a cheap
# len(text)//4 heuristic; trims history first then evidence (lowest-
# score chunks dropped) until under the cap.  Defensive backstop —
# a pathological turn (4 long-history turns + max-budget evidence +
# memory loop) could otherwise push toward Claude's context limit.
PER_TURN_INPUT_TOKEN_CAP: int = int(
    os.environ.get("PER_TURN_INPUT_TOKEN_CAP", "10000")
)
# Floor: never trim evidence below this many tokens — better to fail
# loud than ship an empty prompt.
MIN_EVIDENCE_AFTER_TRIM: int = int(
    os.environ.get("MIN_EVIDENCE_AFTER_TRIM", "2000")
)

# Phase G — smarter conversation-history packing.
# Older turns keep only the question (the answer body is the bulky part —
# 1-2K tokens of cited prose).  The most-recent N turns keep full Q+A so
# follow-ups like "and what about 140 A?" still resolve.  Hard cap on
# total turns included.  Per-answer character cap protects against
# pathologically long historic answers.
HISTORY_KEEP_RECENT_FULL: int = int(
    os.environ.get("HISTORY_KEEP_RECENT_FULL", "1")
)
HISTORY_KEEP_QUESTIONS_ONLY: int = int(
    os.environ.get("HISTORY_KEEP_QUESTIONS_ONLY", "4")
)
HISTORY_ANSWER_MAX_CHARS: int = int(
    os.environ.get("HISTORY_ANSWER_MAX_CHARS", "2000")
)

# Phase H — coverage gate (heuristic, no LLM).  When ON, the responder
# inspects retrieval quality before the Claude call and stamps a
# strength label (strong / moderate / weak / absent) into the evidence
# event.  Phase J reads this to cap final confidence.  Default ON
# (the gate itself only emits + caps; no Claude calls added).
COVERAGE_GATE_ENABLED: bool = _env_bool("COVERAGE_GATE_ENABLED", default=True)
COVERAGE_STRONG_THRESHOLD: float = float(
    os.environ.get("COVERAGE_STRONG_THRESHOLD", "0.030")
)
COVERAGE_MODERATE_THRESHOLD: float = float(
    os.environ.get("COVERAGE_MODERATE_THRESHOLD", "0.020")
)
COVERAGE_WEAK_THRESHOLD: float = float(
    os.environ.get("COVERAGE_WEAK_THRESHOLD", "0.010")
)

# Phase I — grounding verifier (heuristic, no LLM).  Three checks after
# Claude returns: citation presence (numeric claims need [N] markers),
# citation validity (every [N] resolves to a real evidence chunk), and
# numeric anchor (every "200 A" / "25%" appears verbatim in evidence).
# Default ON: result is computed + logged + persisted but only caps
# final confidence when GROUNDING_VERIFIER_ENFORCE is also true.  Lets
# us run shadow mode for a week before promoting.
GROUNDING_VERIFIER_ENABLED: bool = _env_bool("GROUNDING_VERIFIER_ENABLED", default=True)
GROUNDING_VERIFIER_ENFORCE: bool = _env_bool("GROUNDING_VERIFIER_ENFORCE", default=False)
# Whether to trigger an artifact retry with a grounding hint when the
# verifier flags multiple unanchored claims on an artifact intent.
# Defaults OFF — adds 1 Claude call per failed-grounding artifact turn,
# only worth it once telemetry shows the retries actually improve outcomes.
GROUNDING_RETRY_ON_ARTIFACT_FAILURE: bool = _env_bool(
    "GROUNDING_RETRY_ON_ARTIFACT_FAILURE", default=False,
)

# Phase J — confidence calibration.  When ON, the final confidence_band
# emitted to the user is the MIN of (Claude's claim, coverage_cap from
# Phase H, grounding_cap from Phase I).  When OFF, behaviour matches
# pre-Phase-J (Claude's raw claim wins).  Default ON.
CONFIDENCE_CALIBRATION_ENABLED: bool = _env_bool(
    "CONFIDENCE_CALIBRATION_ENABLED", default=True,
)

# Optional dev-mode telemetry — when ON, the responder emits a `metrics`
# SSE event between the answer event and `done`, carrying the per-turn
# cost / coverage / grounding / confidence breakdown.  Frontend dev panels
# consume it; production should keep this OFF (the same data is persisted
# to session_queries JSONB columns and read from there for dashboards).
EMIT_METRICS_EVENT: bool = _env_bool("EMIT_METRICS_EVENT", default=False)


def ensure_storage_dirs() -> None:
    """Create storage directories on startup if they do not exist."""
    DOCUMENTS_DIR.mkdir(parents=True, exist_ok=True)

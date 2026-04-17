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
LLAMA_CLOUD_API_KEY: str = os.environ.get("LLAMA_CLOUD_API_KEY", "")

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


def ensure_storage_dirs() -> None:
    """Create storage directories on startup if they do not exist."""
    DOCUMENTS_DIR.mkdir(parents=True, exist_ok=True)

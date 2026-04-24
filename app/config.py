import os
from pathlib import Path

# ── Load .env manually (no external dependency) ──────────────────────────────
_ENV_FILE = Path(__file__).parent.parent / ".env"
if _ENV_FILE.exists():
    for _line in _ENV_FILE.read_text().splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _key, _, _val = _line.partition("=")
            _k = _key.strip()
            if not os.environ.get(_k):
                os.environ[_k] = _val.strip()

# ── Base paths ────────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent
REPO_ROOT = BASE_DIR.parent
STORAGE_ROOT = REPO_ROOT / "storage"
DOCUMENTS_DIR = STORAGE_ROOT / "documents"

# ── Anthropic ─────────────────────────────────────────────────────────────────
ANTHROPIC_API_KEY: str = os.environ.get("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL: str = os.environ.get(
    "ANTHROPIC_MODEL", "claude-haiku-4-5-20251001"
)

# Concurrent Claude vision calls during the structure phase.
# Default 2 keeps a 48-page ingest within Haiku Tier 1's ITPM bucket
# (50K input tokens/min).  Bump when you upgrade tier or verify
# headroom on larger docs.
INGEST_MAX_WORKERS: int = int(os.environ.get("INGEST_MAX_WORKERS", "2"))

# ── Public-boundary auth + CORS ──────────────────────────────────────────────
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

# ── Postgres + Redis + Weaviate ──────────────────────────────────────────────
DATABASE_URL: str = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:postgres@localhost:5432/prox",
)
REDIS_URL: str = os.environ.get("REDIS_URL", "redis://localhost:6379")
WEAVIATE_URL: str = os.environ.get("WEAVIATE_URL", "http://localhost:8080")
WEAVIATE_COLLECTION: str = os.environ.get("WEAVIATE_COLLECTION", "Chunks")
SEARCH_BACKEND: str = "weaviate"

# ── Turn trace (single structured JSONL per turn) ────────────────────────────
TURN_TRACE_ENABLED: bool = True
TURN_TRACE_PATH: str = str(BASE_DIR.parent / "logs" / "turn_trace.jsonl")

# ── Feature flags ────────────────────────────────────────────────────────────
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

# ── Anthropic memory tool (per docs.anthropic.com/.../tools/memory-tool) ────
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


def ensure_storage_dirs() -> None:
    """Create storage directories on startup if they do not exist."""
    DOCUMENTS_DIR.mkdir(parents=True, exist_ok=True)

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


def ensure_storage_dirs() -> None:
    """Create storage directories on startup if they do not exist."""
    DOCUMENTS_DIR.mkdir(parents=True, exist_ok=True)

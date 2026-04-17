"""
Thread-safe lazy loader for the ``data/*.json`` files.

Files are loaded once per process and held in memory — they're small
(< 100 KB each) and read-only at runtime.  Tests can call
:func:`reload` after modifying a file to re-read it.
"""

from __future__ import annotations

import json
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

# ── Paths ────────────────────────────────────────────────────────────────────

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DATA_DIR = _REPO_ROOT / "data"

# Name → absolute path.  New files added to data/ should be registered here.
FILES: dict[str, Path] = {
    "duty_cycle_curves":     _DATA_DIR / "duty_cycle_curves.json",
    "polarity_matrix":       _DATA_DIR / "polarity_matrix.json",
    "welding_settings":      _DATA_DIR / "welding_settings.json",
    "safety_notices":        _DATA_DIR / "safety_notices.json",
    "troubleshooting_index": _DATA_DIR / "troubleshooting_index.json",
    "synonyms":              _DATA_DIR / "synonyms.json",
}

_cache: dict[str, dict] = {}
_lock = threading.Lock()


def load(name: str) -> dict:
    """Return the contents of data/<name>.json, loading it on first access.

    Raises FileNotFoundError if the file does not exist — a programming
    error, not a lookup miss.
    """
    if name in _cache:
        return _cache[name]
    if name not in FILES:
        raise KeyError(f"Unknown data file: {name!r}. Known: {sorted(FILES)}")

    path = FILES[name]
    if not path.exists():
        raise FileNotFoundError(f"Data file missing: {path}")

    with _lock:
        if name in _cache:  # double-checked locking
            return _cache[name]
        with path.open("r", encoding="utf-8") as f:
            _cache[name] = json.load(f)
    return _cache[name]


def reload(name: str | None = None) -> None:
    """Clear the cache so the next load() re-reads from disk.

    Passing a specific name clears only that entry; None clears everything.
    """
    with _lock:
        if name is None:
            _cache.clear()
        else:
            _cache.pop(name, None)


def version_of(name: str) -> int:
    """Return the ``_meta.version`` for a data file, or 0 if absent."""
    data = load(name)
    return int((data.get("_meta") or {}).get("version", 0))


# ── Text normalisation helpers (shared by multiple tools) ───────────────────

_PUNCT_TABLE = str.maketrans({
    c: " " for c in r"""!"#$%&()*+,./:;<=>?@[\]^`{|}~"""
})


def normalise_text(s: str) -> str:
    """Lowercase, collapse whitespace, strip most punctuation.  Used for
    fuzzy lookup keys (symptoms, scenarios)."""
    if not s:
        return ""
    return " ".join(s.lower().translate(_PUNCT_TABLE).split())

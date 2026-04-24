"""Ingestion pipeline — 5 phases.

Each phase is a function in its own module:

  ``parse``       → ``parse.run_parse``          — pdfplumber text + PyMuPDF images
  ``structure``   → ``structure.run_structure``  — Claude vision page structurer
  ``reconstruct`` → ``reconstruct.run_reconstruct`` — group pages by section
  ``chunk``       → ``chunk.run_chunk``          — split into retrieval chunks
  ``embed``       → ``embed.run_embed``          — BGE-M3 + Weaviate

Callers invoke :func:`run_phase` with one of ``PHASES``.

Phase modules are imported lazily so ``from app.ingestion import chunker``
doesn't pull in ``anthropic``, torch, or weaviate client modules.
"""

from __future__ import annotations

import importlib
from typing import Callable


PHASES: tuple[str, ...] = ("parse", "structure", "reconstruct", "chunk", "embed")


_PHASE_MODULES: dict[str, tuple[str, str]] = {
    "parse":       ("app.ingestion.parse",        "run_parse"),
    "structure":   ("app.ingestion.structure",    "run_structure"),
    "reconstruct": ("app.ingestion.reconstruct",  "run_reconstruct"),
    "chunk":       ("app.ingestion.chunk",        "run_chunk"),
    "embed":       ("app.ingestion.embed",        "run_embed"),
}


def run_phase(phase: str, document_id: str, progress_cb: Callable[[int, str], None] | None = None):
    """Run one phase by name. ``progress_cb(percent, message)`` optional."""
    entry = _PHASE_MODULES.get(phase)
    if entry is None:
        raise ValueError(f"Unknown ingestion phase: {phase!r}. Known: {PHASES}")
    module_name, fn_name = entry
    module = importlib.import_module(module_name)
    fn = getattr(module, fn_name)
    return fn(document_id, progress_cb) if progress_cb is not None else fn(document_id)


__all__ = ["PHASES", "run_phase"]

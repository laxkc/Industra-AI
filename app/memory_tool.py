"""Anthropic memory-tool backend — file-based, per-session.

Implements the 6 commands documented in the official Claude memory tool
spec (``view`` / ``create`` / ``str_replace`` / ``insert`` / ``delete`` /
``rename``).  Subclasses ``anthropic.lib.tools.BetaAbstractMemoryTool``
so the SDK handles tool-loop dispatch — we own the storage backend +
path safety + return-value formatting.

Storage layout
--------------
``storage/memories/<session_id>/<file>``

Each session gets its own directory.  A path like ``/memories/notes.md``
in Claude's view becomes ``storage/memories/<session_id>/notes.md`` on
disk.  Cross-session leakage is impossible because every path is
resolved + clamped to the session's subdirectory.

Security (per the docs §Security considerations)
------------------------------------------------
1. Every input path is required to start with ``/memories``.
2. Resolved canonical path must remain within the session subdirectory.
3. ``..`` / ``..\\`` / URL-encoded traversal sequences are rejected.
4. Files are size-capped (10 KB per file, 50 KB total per session).
5. Returned listings exclude hidden files + ``node_modules`` per docs.

What this module does NOT do
----------------------------
- No automatic TTL / cleanup (cron / on-session-delete handles it).
- No encryption at rest (defer until we have a real threat model).
- No sensitive-info scrubbing (Claude usually refuses; defer until
  drift is observed).
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from urllib.parse import unquote

from anthropic.lib.tools import BetaAbstractMemoryTool
from anthropic.types.beta import (
    BetaMemoryTool20250818CreateCommand,
    BetaMemoryTool20250818DeleteCommand,
    BetaMemoryTool20250818InsertCommand,
    BetaMemoryTool20250818RenameCommand,
    BetaMemoryTool20250818StrReplaceCommand,
    BetaMemoryTool20250818ViewCommand,
)

logger = logging.getLogger(__name__)


# ── Constants ──────────────────────────────────────────────────────────────

MAX_FILE_BYTES = 10 * 1024            # 10 KB per file
MAX_TOTAL_BYTES = 50 * 1024           # 50 KB per session
MAX_FILE_LINES = 999_999              # per docs
EXCLUDED_NAMES = {"node_modules"}     # per docs
LINE_NUMBER_WIDTH = 6                 # right-aligned, space-padded, per docs


# ── Public entry point ─────────────────────────────────────────────────────

class SessionMemoryTool(BetaAbstractMemoryTool):
    """File-system backend scoped to a single session.

    Instantiate one per Claude call: ``SessionMemoryTool(session_id, root)``.
    The SDK's ``run_tools`` helper drives the dispatch loop; each method
    here returns a documented return-value string per the spec.
    """

    def __init__(
        self,
        session_id: str,
        memories_root: Path,
        *,
        writes_enabled: bool = True,
    ) -> None:
        super().__init__()
        if not session_id or not isinstance(session_id, str):
            raise ValueError("session_id must be a non-empty string")
        # Per-session subdirectory provides automatic isolation.  Even
        # if path validation has a bug, ``..`` chain at most lands in
        # ``storage/memories/`` (sibling sessions), never outside it.
        self._session_root = (memories_root / session_id).resolve()
        self._memories_root = memories_root.resolve()
        self._writes_enabled = writes_enabled

    # ── Path safety ────────────────────────────────────────────────────────

    def _resolve_safe(self, path: str) -> Path:
        """Map an Anthropic-style ``/memories/...`` path to a real disk
        path inside this session's subdirectory.  Raises ``ValueError``
        for anything that escapes."""
        if not isinstance(path, str) or not path:
            raise ValueError("path must be a non-empty string")
        # Defence against URL-encoded traversal.
        decoded = unquote(path)
        # All paths must start with ``/memories``.
        if not decoded.startswith("/memories"):
            raise ValueError(f"path must start with /memories: {path}")
        # Strip the leading sentinel; everything else is relative.
        relative = decoded[len("/memories"):].lstrip("/")
        # Reject literal traversal segments after stripping.
        for part in Path(relative).parts:
            if part in ("..", "."):
                raise ValueError(f"path contains traversal segment: {path}")
        candidate = (self._session_root / relative).resolve()
        # Final containment check — canonical path must be inside session root.
        try:
            candidate.relative_to(self._session_root)
        except ValueError as exc:
            raise ValueError(f"path escapes session root: {path}") from exc
        return candidate

    def _ensure_session_dir(self) -> None:
        self._session_root.mkdir(parents=True, exist_ok=True)

    def _total_used_bytes(self) -> int:
        if not self._session_root.exists():
            return 0
        total = 0
        for p in self._session_root.rglob("*"):
            if p.is_file():
                total += p.stat().st_size
        return total

    def _writes_blocked(self) -> str | None:
        """Return an error string when writes are disabled, else None."""
        if not self._writes_enabled:
            return "Error: memory writes are disabled (SESSION_MEMORY_WRITE_ENABLED=False)."
        return None

    # ── Commands ───────────────────────────────────────────────────────────

    def view(self, command: BetaMemoryTool20250818ViewCommand) -> str:
        try:
            target = self._resolve_safe(command.path)
        except ValueError as exc:
            return f"Error: {exc}"
        if not target.exists():
            return f"The path {command.path} does not exist. Please provide a valid path."
        if target.is_dir():
            return self._format_dir_listing(command.path, target)
        return self._format_file_view(command.path, target, command.view_range)

    def create(self, command: BetaMemoryTool20250818CreateCommand) -> str:
        if (msg := self._writes_blocked()) is not None:
            return msg
        try:
            target = self._resolve_safe(command.path)
        except ValueError as exc:
            return f"Error: {exc}"
        if target.exists():
            return f"Error: File {command.path} already exists"
        body = command.file_text or ""
        if len(body.encode("utf-8")) > MAX_FILE_BYTES:
            return f"Error: file_text exceeds per-file limit of {MAX_FILE_BYTES} bytes."
        if self._total_used_bytes() + len(body.encode("utf-8")) > MAX_TOTAL_BYTES:
            return f"Error: per-session memory budget of {MAX_TOTAL_BYTES} bytes exhausted."
        self._ensure_session_dir()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
        return f"File created successfully at: {command.path}"

    def str_replace(self, command: BetaMemoryTool20250818StrReplaceCommand) -> str:
        if (msg := self._writes_blocked()) is not None:
            return msg
        try:
            target = self._resolve_safe(command.path)
        except ValueError as exc:
            return f"Error: {exc}"
        if not target.exists() or target.is_dir():
            return f"Error: The path {command.path} does not exist. Please provide a valid path."
        text = target.read_text(encoding="utf-8")
        old = command.old_str
        new = command.new_str
        count = text.count(old)
        if count == 0:
            return (
                f"No replacement was performed, old_str `{old}` "
                f"did not appear verbatim in {command.path}."
            )
        if count > 1:
            # Per docs: list every line containing the duplicate.
            lines = text.splitlines()
            line_nos = [
                str(i + 1) for i, ln in enumerate(lines) if old in ln
            ]
            return (
                f"No replacement was performed. Multiple occurrences of old_str "
                f"`{old}` in lines: {', '.join(line_nos)}. Please ensure it is unique"
            )
        new_text = text.replace(old, new, 1)
        if len(new_text.encode("utf-8")) > MAX_FILE_BYTES:
            return f"Error: edit would exceed per-file limit of {MAX_FILE_BYTES} bytes."
        target.write_text(new_text, encoding="utf-8")
        # Per docs: include a snippet of the edited file with line numbers.
        snippet = self._format_file_view(command.path, target, view_range=None)
        return "The memory file has been edited.\n" + snippet

    def insert(self, command: BetaMemoryTool20250818InsertCommand) -> str:
        if (msg := self._writes_blocked()) is not None:
            return msg
        try:
            target = self._resolve_safe(command.path)
        except ValueError as exc:
            return f"Error: {exc}"
        if not target.exists() or target.is_dir():
            return f"Error: The path {command.path} does not exist"
        text = target.read_text(encoding="utf-8")
        lines = text.splitlines(keepends=False)
        n = len(lines)
        if not (0 <= command.insert_line <= n):
            return (
                f"Error: Invalid `insert_line` parameter: {command.insert_line}. "
                f"It should be within the range of lines of the file: [0, {n}]"
            )
        new_block = command.insert_text or ""
        new_lines = new_block.split("\n")
        # ``insert_line`` is the 0-indexed line AFTER which the new text lands.
        merged = lines[:command.insert_line] + new_lines + lines[command.insert_line:]
        new_text = "\n".join(merged)
        if not new_text.endswith("\n") and text.endswith("\n"):
            new_text += "\n"
        if len(new_text.encode("utf-8")) > MAX_FILE_BYTES:
            return f"Error: insert would exceed per-file limit of {MAX_FILE_BYTES} bytes."
        target.write_text(new_text, encoding="utf-8")
        return f"The file {command.path} has been edited."

    def delete(self, command: BetaMemoryTool20250818DeleteCommand) -> str:
        if (msg := self._writes_blocked()) is not None:
            return msg
        try:
            target = self._resolve_safe(command.path)
        except ValueError as exc:
            return f"Error: {exc}"
        if not target.exists():
            return f"Error: The path {command.path} does not exist"
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        return f"Successfully deleted {command.path}"

    def rename(self, command: BetaMemoryTool20250818RenameCommand) -> str:
        if (msg := self._writes_blocked()) is not None:
            return msg
        try:
            old = self._resolve_safe(command.old_path)
            new = self._resolve_safe(command.new_path)
        except ValueError as exc:
            return f"Error: {exc}"
        if not old.exists():
            return f"Error: The path {command.old_path} does not exist"
        if new.exists():
            return f"Error: The destination {command.new_path} already exists"
        new.parent.mkdir(parents=True, exist_ok=True)
        old.rename(new)
        return f"Successfully renamed {command.old_path} to {command.new_path}"

    # ── Format helpers ─────────────────────────────────────────────────────

    def _format_dir_listing(self, displayed_path: str, target: Path) -> str:
        """Per docs: header + size + path lines, tab-separated, up to 2
        levels deep, excluding hidden + node_modules."""
        lines: list[str] = [
            f"Here're the files and directories up to 2 levels deep in "
            f"{displayed_path}, excluding hidden items and node_modules:"
        ]
        # Include the directory itself first.
        try:
            self_size = sum(p.stat().st_size for p in target.rglob("*") if p.is_file())
        except FileNotFoundError:
            self_size = 0
        lines.append(f"{_human_size(self_size)}\t{displayed_path}")
        for entry in self._walk_two_deep(target):
            rel = entry.relative_to(target).as_posix()
            shown = displayed_path.rstrip("/") + "/" + rel
            size = entry.stat().st_size if entry.is_file() else sum(
                p.stat().st_size for p in entry.rglob("*") if p.is_file()
            )
            lines.append(f"{_human_size(size)}\t{shown}")
        return "\n".join(lines)

    def _walk_two_deep(self, root: Path) -> list[Path]:
        out: list[Path] = []
        if not root.is_dir():
            return out
        for level1 in sorted(root.iterdir(), key=lambda p: p.name):
            if level1.name.startswith(".") or level1.name in EXCLUDED_NAMES:
                continue
            out.append(level1)
            if level1.is_dir():
                for level2 in sorted(level1.iterdir(), key=lambda p: p.name):
                    if level2.name.startswith(".") or level2.name in EXCLUDED_NAMES:
                        continue
                    out.append(level2)
        return out

    def _format_file_view(
        self,
        displayed_path: str,
        target: Path,
        view_range: list[int] | None,
    ) -> str:
        text = target.read_text(encoding="utf-8")
        lines = text.splitlines()
        if len(lines) > MAX_FILE_LINES:
            return f"File {displayed_path} exceeds maximum line limit of {MAX_FILE_LINES} lines."
        if view_range and len(view_range) == 2:
            start, end = view_range
            start = max(1, start)
            end = min(len(lines), end if end != -1 else len(lines))
            sliced = list(enumerate(lines[start - 1:end], start=start))
        else:
            sliced = list(enumerate(lines, start=1))
        body_lines = [
            f"{str(n).rjust(LINE_NUMBER_WIDTH)}\t{content}"
            for n, content in sliced
        ]
        return (
            f"Here's the content of {displayed_path} with line numbers:\n"
            + "\n".join(body_lines)
        )


# ── Module-level helpers ───────────────────────────────────────────────────

def _human_size(n: int) -> str:
    """Tab-friendly human-readable size: ``5.5K`` / ``1.2M`` / ``123``."""
    if n < 1024:
        return f"{n}"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f}K"
    if n < 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024):.1f}M"
    return f"{n / (1024 * 1024 * 1024):.1f}G"


def cleanup_session_memory(session_id: str, memories_root: Path) -> None:
    """Recursive delete of a session's memory directory.  Safe no-op if
    the directory doesn't exist.  Called on session deletion."""
    if not session_id or not isinstance(session_id, str):
        return
    target = (memories_root / session_id).resolve()
    try:
        target.relative_to(memories_root.resolve())
    except ValueError:
        # Defensive — refuse to delete anything outside the memories root.
        return
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)


__all__ = [
    "SessionMemoryTool",
    "cleanup_session_memory",
    "MAX_FILE_BYTES",
    "MAX_TOTAL_BYTES",
]

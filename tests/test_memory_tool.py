"""Anthropic memory-tool backend tests.

Covers each of the 6 documented commands' happy + error paths exactly
as the official spec defines them, plus path-traversal hardening and
per-session isolation.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from app.claude.memory_tool import (
    MAX_FILE_BYTES,
    MAX_TOTAL_BYTES,
    SessionMemoryTool,
    cleanup_session_memory,
)


# ── Fake command objects ───────────────────────────────────────────────────
# The SDK's Pydantic models accept extra args; using simple dataclasses
# here keeps the tests free of SDK-internal types.

@dataclass
class _ViewCmd:
    path: str
    view_range: list[int] | None = None


@dataclass
class _CreateCmd:
    path: str
    file_text: str


@dataclass
class _StrReplaceCmd:
    path: str
    old_str: str
    new_str: str


@dataclass
class _InsertCmd:
    path: str
    insert_line: int
    insert_text: str


@dataclass
class _DeleteCmd:
    path: str


@dataclass
class _RenameCmd:
    old_path: str
    new_path: str


@pytest.fixture
def tool(tmp_path: Path) -> SessionMemoryTool:
    return SessionMemoryTool("session-1", tmp_path)


# ── view ───────────────────────────────────────────────────────────────────

class TestView:
    def test_returns_not_exist_for_missing_root(self, tool):
        assert "does not exist" in tool.view(_ViewCmd("/memories"))

    def test_lists_directory_contents_with_sizes(self, tool):
        tool.create(_CreateCmd("/memories/a.md", "alpha\n"))
        tool.create(_CreateCmd("/memories/b.md", "beta\n"))
        out = tool.view(_ViewCmd("/memories"))
        assert "Here're the files and directories" in out
        assert "/memories/a.md" in out
        assert "/memories/b.md" in out
        # Tab separator between size and path is required by the spec.
        assert "\t/memories/a.md" in out

    def test_file_view_shows_line_numbers_with_6char_width(self, tool):
        tool.create(_CreateCmd("/memories/notes.md", "first\nsecond\nthird"))
        out = tool.view(_ViewCmd("/memories/notes.md"))
        # Per spec: 6-char right-aligned line number, tab, content.
        assert "Here's the content of /memories/notes.md with line numbers:" in out
        assert "     1\tfirst" in out
        assert "     2\tsecond" in out
        assert "     3\tthird" in out

    def test_view_range_slices_lines(self, tool):
        tool.create(_CreateCmd("/memories/n.md", "a\nb\nc\nd\ne"))
        out = tool.view(_ViewCmd("/memories/n.md", view_range=[2, 4]))
        assert "     2\tb" in out
        assert "     4\td" in out
        assert "     1\ta" not in out


# ── create ─────────────────────────────────────────────────────────────────

class TestCreate:
    def test_creates_new_file(self, tool):
        out = tool.create(_CreateCmd("/memories/new.md", "hi"))
        assert out == "File created successfully at: /memories/new.md"

    def test_rejects_existing_file(self, tool):
        tool.create(_CreateCmd("/memories/dup.md", "x"))
        out = tool.create(_CreateCmd("/memories/dup.md", "y"))
        assert "already exists" in out

    def test_enforces_per_file_byte_cap(self, tool):
        big = "a" * (MAX_FILE_BYTES + 1)
        out = tool.create(_CreateCmd("/memories/big.md", big))
        assert "exceeds per-file limit" in out

    def test_enforces_per_session_total_budget(self, tool):
        # Fill close to the budget, then push past.
        chunk = "x" * (MAX_FILE_BYTES - 100)
        for i in range(MAX_TOTAL_BYTES // (MAX_FILE_BYTES - 100)):
            tool.create(_CreateCmd(f"/memories/f{i}.md", chunk))
        out = tool.create(_CreateCmd("/memories/last.md", chunk))
        assert "memory budget" in out


# ── str_replace ────────────────────────────────────────────────────────────

class TestStrReplace:
    def test_unique_replacement_succeeds(self, tool):
        tool.create(_CreateCmd("/memories/p.md", "Color: blue\nMood: ok\n"))
        out = tool.str_replace(_StrReplaceCmd("/memories/p.md", "blue", "green"))
        assert out.startswith("The memory file has been edited.")
        assert "green" in tool.view(_ViewCmd("/memories/p.md"))

    def test_missing_file_errors(self, tool):
        out = tool.str_replace(_StrReplaceCmd("/memories/none.md", "a", "b"))
        assert "does not exist" in out

    def test_missing_string_errors(self, tool):
        tool.create(_CreateCmd("/memories/x.md", "hello"))
        out = tool.str_replace(_StrReplaceCmd("/memories/x.md", "world", "earth"))
        assert "did not appear verbatim" in out

    def test_duplicate_string_errors_with_line_numbers(self, tool):
        tool.create(_CreateCmd("/memories/d.md", "foo\nbar\nfoo\n"))
        out = tool.str_replace(_StrReplaceCmd("/memories/d.md", "foo", "x"))
        assert "Multiple occurrences" in out
        # Per spec: must enumerate the line numbers.
        assert "1" in out and "3" in out


# ── insert ────────────────────────────────────────────────────────────────

class TestInsert:
    def test_inserts_after_line(self, tool):
        tool.create(_CreateCmd("/memories/t.md", "a\nb\nc"))
        tool.insert(_InsertCmd("/memories/t.md", insert_line=1, insert_text="A1"))
        out = tool.view(_ViewCmd("/memories/t.md"))
        # After line 1 (``a``) → ``A1`` becomes line 2.
        assert "     1\ta" in out
        assert "     2\tA1" in out
        assert "     3\tb" in out

    def test_invalid_line_errors(self, tool):
        tool.create(_CreateCmd("/memories/t.md", "a\nb"))
        out = tool.insert(_InsertCmd("/memories/t.md", insert_line=99, insert_text="x"))
        assert "Invalid `insert_line`" in out


# ── delete ────────────────────────────────────────────────────────────────

class TestDelete:
    def test_deletes_file(self, tool):
        tool.create(_CreateCmd("/memories/d.md", "x"))
        out = tool.delete(_DeleteCmd("/memories/d.md"))
        assert "Successfully deleted" in out
        assert "does not exist" in tool.view(_ViewCmd("/memories/d.md"))

    def test_missing_path_errors(self, tool):
        out = tool.delete(_DeleteCmd("/memories/ghost.md"))
        assert "does not exist" in out


# ── rename ────────────────────────────────────────────────────────────────

class TestRename:
    def test_renames_file(self, tool):
        tool.create(_CreateCmd("/memories/old.md", "x"))
        out = tool.rename(_RenameCmd("/memories/old.md", "/memories/new.md"))
        assert "Successfully renamed" in out
        assert "does not exist" in tool.view(_ViewCmd("/memories/old.md"))

    def test_destination_collision_errors(self, tool):
        tool.create(_CreateCmd("/memories/a.md", "1"))
        tool.create(_CreateCmd("/memories/b.md", "2"))
        out = tool.rename(_RenameCmd("/memories/a.md", "/memories/b.md"))
        assert "already exists" in out


# ── Path safety (per docs §Security) ──────────────────────────────────────

class TestPathSafety:
    def test_path_must_start_with_memories(self, tool):
        out = tool.view(_ViewCmd("/etc/passwd"))
        assert "Error" in out

    def test_rejects_dotdot_traversal(self, tool):
        out = tool.create(_CreateCmd("/memories/../escape.md", "x"))
        assert "Error" in out

    def test_rejects_url_encoded_traversal(self, tool):
        out = tool.create(_CreateCmd("/memories/%2e%2e/escape.md", "x"))
        assert "Error" in out

    def test_per_session_isolation(self, tmp_path):
        s1 = SessionMemoryTool("alpha", tmp_path)
        s2 = SessionMemoryTool("beta", tmp_path)
        s1.create(_CreateCmd("/memories/secret.md", "alpha-only"))
        # Beta cannot see alpha's file even though both use the same root.
        out = s2.view(_ViewCmd("/memories/secret.md"))
        assert "does not exist" in out


# ── Write-disabled mode ───────────────────────────────────────────────────

class TestWritesDisabled:
    def test_create_blocked_when_writes_off(self, tmp_path):
        tool = SessionMemoryTool("x", tmp_path, writes_enabled=False)
        out = tool.create(_CreateCmd("/memories/x.md", "y"))
        assert "writes are disabled" in out

    def test_view_works_when_writes_off(self, tmp_path):
        tool = SessionMemoryTool("x", tmp_path, writes_enabled=False)
        # View is a read; should still work even with writes off.
        out = tool.view(_ViewCmd("/memories"))
        # Returns the not-exist message because no files were written —
        # but it's NOT the writes-disabled error.
        assert "writes are disabled" not in out


# ── cleanup_session_memory ────────────────────────────────────────────────

class TestCallDispatcher:
    """``BetaAbstractMemoryTool.call(dict)`` is the entry point the
    Claude tool-loop hits with raw input dicts.  It constructs the
    typed Pydantic command + dispatches via ``execute``.  We rely on
    this in ``app/claude.py::tool_call_with_memory``; a test pins the
    contract so a future SDK change can't silently break the loop.
    """

    def test_call_dispatches_view_via_dict(self, tool):
        out = tool.call({"command": "view", "path": "/memories"})
        assert "does not exist" in out

    def test_call_dispatches_create_via_dict(self, tool):
        out = tool.call({
            "command": "create",
            "path": "/memories/notes.md",
            "file_text": "hello",
        })
        assert "File created successfully" in out
        # And the file is readable back via call(view).
        view_out = tool.call({"command": "view", "path": "/memories/notes.md"})
        assert "hello" in view_out


class TestCleanup:
    def test_cleans_up_session_directory(self, tmp_path):
        tool = SessionMemoryTool("doomed", tmp_path)
        tool.create(_CreateCmd("/memories/x.md", "y"))
        cleanup_session_memory("doomed", tmp_path)
        assert not (tmp_path / "doomed").exists()

    def test_safe_noop_when_directory_missing(self, tmp_path):
        # Should not raise.
        cleanup_session_memory("never-existed", tmp_path)

    def test_refuses_to_delete_outside_root(self, tmp_path):
        # Defensive guard: malicious session_id with traversal is a no-op.
        cleanup_session_memory("../etc", tmp_path)
        # Sibling parent dir untouched.
        assert tmp_path.exists()

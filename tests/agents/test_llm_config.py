"""Phase R-1 regression — the Anthropic model id flows through
``app.config.ANTHROPIC_MODEL`` and is never hardcoded in the call
sites.  Without this the responder + ingestion path are pinned to
whatever literal was last committed, and deploys can't override.
"""

from __future__ import annotations

from types import SimpleNamespace

from app import config as _cfg
from app.agents import _llm


class _RecordingClient:
    """Stub _ClientLike that records every model= arg it sees."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def tool_call(
        self,
        system: str,
        user: str,
        tool: dict,
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
    ) -> dict | None:
        self.calls.append({
            "model": model,
            "tool": tool.get("name"),
            "max_tokens": max_tokens,
        })
        # Return a minimal valid tool-input dict so callers treat it as success.
        return {"ok": True}


def test_default_model_reads_from_config(monkeypatch):
    """call_tool_use with no explicit ``model=`` reads the current
    ``app.config.ANTHROPIC_MODEL`` value at call time."""
    monkeypatch.setattr(_cfg, "ANTHROPIC_MODEL", "test-model-id-123")
    rec = _RecordingClient()
    _llm.set_client(rec)
    try:
        out = _llm.call_tool_use(
            system="sys", user="hi",
            tool={"name": "submit_response", "input_schema": {}},
        )
        assert out == {"ok": True}
        assert rec.calls, "tool_call was not invoked"
        assert rec.calls[-1]["model"] == "test-model-id-123"
    finally:
        _llm.set_client(None)


def test_default_model_default_is_dated_haiku(monkeypatch):
    """When ``ANTHROPIC_MODEL`` env is unset, the module-level constant
    in app.config resolves to the dated Haiku 4.5 variant.  Prevents a
    regression to the short alias ``claude-haiku-4-5`` that some
    accounts can't resolve."""
    # The value is set at import time; read the current value and pin
    # the invariant that it starts with the documented prefix.
    assert _cfg.ANTHROPIC_MODEL.startswith("claude-haiku-4-5"), (
        f"ANTHROPIC_MODEL drifted from dated Haiku default: {_cfg.ANTHROPIC_MODEL}"
    )
    # Default must be the dated variant, not the bare alias.
    if _cfg.ANTHROPIC_MODEL != "claude-haiku-4-5-20251001":
        # Only acceptable when the env var is set to override.
        import os
        assert os.environ.get("ANTHROPIC_MODEL"), (
            "ANTHROPIC_MODEL default must be the dated Haiku 4.5 id "
            "unless overridden by env"
        )


def test_call_tool_use_explicit_model_beats_default(monkeypatch):
    """Explicit ``model=`` kwarg still takes precedence (env override
    is the fallback, not a forced value)."""
    monkeypatch.setattr(_cfg, "ANTHROPIC_MODEL", "default-config-id")
    rec = _RecordingClient()
    _llm.set_client(rec)
    try:
        _llm.call_tool_use(
            system="sys", user="hi",
            tool={"name": "submit_response", "input_schema": {}},
            model="explicit-id",
        )
        assert rec.calls[-1]["model"] == "explicit-id"
    finally:
        _llm.set_client(None)


def test_no_hardcoded_haiku_alias_outside_config():
    """Grep-in-test guardrail: no module under app/ may carry the bare
    short alias ``claude-haiku-4-5`` outside app/config.py."""
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent.parent / "app"
    offenders: list[str] = []
    for path in root.rglob("*.py"):
        if path.as_posix().endswith("app/config.py"):
            continue
        text = path.read_text(encoding="utf-8")
        # Catch both the bare alias and any accidental other literal.
        for needle in ('"claude-haiku-4-5"', "'claude-haiku-4-5'"):
            if needle in text:
                offenders.append(f"{path}: {needle}")
    assert offenders == [], (
        "Hardcoded model alias found outside app/config.py:\n"
        + "\n".join(offenders)
    )

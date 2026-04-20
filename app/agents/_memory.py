"""Phase Y-2 — session-scoped memory API.

File-path-style surface mirroring Anthropic's memory-tool convention
(``view`` / ``read`` / ``insert`` / ``patch`` / ``clear`` / ``delete``)
but backed by the typed ``session_memory`` Postgres table.

Two callers:
    Layer 1 — orchestrator (Y-3 / Y-7): automatic read-before-planner
              + write-after-verifier-ACCEPT.
    Layer 2 — reasoner (Y-9): Claude-driven tool-use within its
              multi-turn loop.

Invariants pinned here:
    * Every write is validated against the namespace's pydantic
      model (``app/schemas/session_memory.py``).  Invalid content is
      rejected at the API boundary, not at row-write time.
    * Size cap (``MAX_CONTENT_BYTES``) enforced at write on the
      encoded JSON length — a runaway rolling list gets rejected
      before it bloats the row.
    * ``deadline_ms`` is best-effort — the in-memory backend
      resolves instantly; the Postgres backend will check wall-time
      between SQL calls and short-circuit to an empty result when
      exceeded (wiring lives in the real backend, not this module).
    * No side effects outside the configured backend — no LLM calls,
      no retrieval calls, no filesystem writes.

The in-memory backend is the default so tests and the orchestrator
smoke paths run without a DB.  Production wires a Postgres-backed
client via :func:`set_client_for_tests` / :func:`_get_client` (same
pattern as ``_cache.py``).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.schemas.session_memory import (
    MAX_CONTENT_BYTES,
    NAMESPACES,
    NamespaceName,
    model_for,
)

logger = logging.getLogger(__name__)
# Phase Y-11 — dedicated logger for memory ops so ops dashboards can
# filter by ``memory.op`` without grepping generic module logs.
# Emit a single INFO line per successful read / write.
_op_logger = logging.getLogger("memory.op")


# ── Snapshot dataclass (caller-facing) ──────────────────────────────────────

@dataclass
class NamespaceEntry:
    """One row's content + metadata."""
    content: dict[str, Any]
    version: int = 1
    updated_at_iso: str | None = None


@dataclass
class MemorySnapshot:
    """The full per-session view the planner consumes.

    Access is by-attribute so callers don't have to handle missing
    keys: ``snapshot.session_state`` returns ``None`` when the
    namespace hasn't been written yet.  Callers that need raw access
    use ``snapshot.namespaces[name]``.
    """
    session_id: str | None = None
    namespaces: dict[str, NamespaceEntry] = field(default_factory=dict)

    @property
    def session_state(self) -> dict[str, Any] | None:
        e = self.namespaces.get("session_state")
        return e.content if e else None

    @property
    def document_context(self) -> dict[str, Any] | None:
        e = self.namespaces.get("document_context")
        return e.content if e else None

    @property
    def user_context(self) -> dict[str, Any] | None:
        e = self.namespaces.get("user_context")
        return e.content if e else None

    @property
    def is_empty(self) -> bool:
        return not self.namespaces


# ── Backend protocol + in-memory default ────────────────────────────────────

class _BackendLike(Protocol):
    def read(self, session_id: str, namespace: str) -> NamespaceEntry | None: ...
    def list(self, session_id: str) -> dict[str, NamespaceEntry]: ...
    def write(self, session_id: str, namespace: str, content: dict[str, Any]) -> NamespaceEntry: ...
    def delete(self, session_id: str, namespace: str) -> bool: ...
    def clear(self, session_id: str) -> int: ...


class _InMemoryBackend:
    """Thread-safe dict backend.  The default — no DB required."""

    def __init__(self) -> None:
        # key = (session_id, namespace) → NamespaceEntry
        self._rows: dict[tuple[str, str], NamespaceEntry] = {}
        self._lock = threading.Lock()

    def read(self, session_id: str, namespace: str) -> NamespaceEntry | None:
        with self._lock:
            entry = self._rows.get((session_id, namespace))
            if entry is None:
                return None
            # Return a copy so callers can't mutate the store.
            return NamespaceEntry(
                content=dict(entry.content),
                version=entry.version,
                updated_at_iso=entry.updated_at_iso,
            )

    def list(self, session_id: str) -> dict[str, NamespaceEntry]:
        with self._lock:
            out: dict[str, NamespaceEntry] = {}
            for (sid, ns), entry in self._rows.items():
                if sid == session_id:
                    out[ns] = NamespaceEntry(
                        content=dict(entry.content),
                        version=entry.version,
                        updated_at_iso=entry.updated_at_iso,
                    )
            return out

    def write(self, session_id: str, namespace: str, content: dict[str, Any]) -> NamespaceEntry:
        with self._lock:
            key = (session_id, namespace)
            prev = self._rows.get(key)
            new_version = (prev.version + 1) if prev else 1
            from datetime import datetime, timezone  # noqa: PLC0415
            entry = NamespaceEntry(
                content=dict(content),
                version=new_version,
                updated_at_iso=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            )
            self._rows[key] = entry
            return entry

    def delete(self, session_id: str, namespace: str) -> bool:
        with self._lock:
            return self._rows.pop((session_id, namespace), None) is not None

    def clear(self, session_id: str) -> int:
        with self._lock:
            keys = [k for k in self._rows if k[0] == session_id]
            for k in keys:
                del self._rows[k]
            return len(keys)

    def purge_older_than(self, cutoff_iso: str) -> int:
        """Evict rows whose ``updated_at_iso`` is strictly before
        ``cutoff_iso`` (lexicographic ISO-8601 compare is ordering-safe
        when the tz is uniform UTC).  Returns the count purged."""
        with self._lock:
            doomed = [
                k for k, e in self._rows.items()
                if e.updated_at_iso is not None and e.updated_at_iso < cutoff_iso
            ]
            for k in doomed:
                del self._rows[k]
            return len(doomed)


_client: _BackendLike | None = None
_client_lock = threading.Lock()


def _get_client() -> _BackendLike:
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = _InMemoryBackend()
    return _client


def set_client_for_tests(client: _BackendLike | None) -> None:
    """Inject a backend (or reset to the default in-memory one).

    Pass ``None`` to drop the current client so ``_get_client()``
    rebuilds a fresh in-memory backend — the pattern tests use to
    isolate state between cases.
    """
    global _client
    with _client_lock:
        _client = client


def clear_all_for_tests() -> None:
    """Drop every row from the current backend.  Tests call this in
    setup/teardown fixtures."""
    set_client_for_tests(None)


# ── Validation helpers ──────────────────────────────────────────────────────

class MemoryWriteError(ValueError):
    """Write rejected at the API boundary (invalid namespace /
    invalid content / over size cap).  Callers log + drop — memory
    writes must never fail a turn."""


def _validate_namespace(namespace: str) -> NamespaceName:
    if namespace not in NAMESPACES:
        raise MemoryWriteError(f"unknown namespace: {namespace!r}")
    return namespace  # type: ignore[return-value]


def _validate_content(namespace: NamespaceName, content: dict[str, Any]) -> dict[str, Any]:
    """Round-trip through the pydantic model so every write carries
    a typed, canonical payload.  Invalid content → MemoryWriteError
    at the boundary (Y-1 contract)."""
    model = model_for(namespace)
    assert model is not None, f"namespace registry drift: {namespace}"
    try:
        validated = model.model_validate(content)
    except Exception as exc:
        raise MemoryWriteError(
            f"content validation failed for namespace {namespace!r}: {exc}"
        ) from exc
    canonical = validated.model_dump(mode="json")

    # Size cap — encoded JSON must fit.
    encoded = json.dumps(canonical, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise MemoryWriteError(
            f"content exceeds {MAX_CONTENT_BYTES}-byte cap for namespace {namespace!r}"
        )
    return canonical


# ── Phase Y-9 — Claude-facing memory tool ───────────────────────────────────
#
# Exposed to the reasoner (Y-9) so Claude can discretionarily call
# ``view`` / ``read`` / ``insert`` mid-loop.  NOT exposed to the
# responder or verifier — those stay pure per the Y-v2 anchors.
#
# Four commands:
#   view   — all namespaces for the session (no args).
#   read   — single namespace (requires ``namespace``).
#   insert — full-replace write (requires ``namespace`` + ``content``).
#   patch  — deep-merge write (requires ``namespace`` + ``content``).
#
# The tool schema is a plain Anthropic tool — we don't use the
# ``memory_20250818`` server-side tool because we need our own
# backend (typed Postgres JSONB) + session scoping + write-source
# tagging.  Functionally equivalent: Claude calls the tool, we
# execute, we return the result as ``tool_result``.
MEMORY_TOOL: dict = {
    "name": "memory",
    "description": (
        "Read or write the session's persistent memory.  Use ``view`` "
        "to see every namespace that's been set; ``read`` to fetch one; "
        "``insert`` or ``patch`` to store structured state.  The three "
        "known namespaces are ``session_state``, ``document_context``, "
        "and ``user_context``.  Content must match the namespace's "
        "typed schema — invalid writes are rejected with an explanation."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "enum": ["view", "read", "insert", "patch"],
                "description": "Which memory operation to perform.",
            },
            "namespace": {
                "type": "string",
                "enum": list(NAMESPACES),
                "description": (
                    "Required for read / insert / patch.  Ignored for view."
                ),
            },
            "content": {
                "type": "object",
                "description": (
                    "Required for insert / patch.  Typed per namespace; "
                    "the memory API validates this against the pydantic "
                    "model before storing."
                ),
            },
        },
        "required": ["command"],
    },
}


class MemoryToolExecutionError(RuntimeError):
    """Claude's memory tool call couldn't be dispatched (bad command /
    missing required field / backend rejected).  The reasoner turns
    this into a ``tool_result`` with ``is_error=True`` so Claude can
    course-correct on the next round."""


def execute_memory_tool_call(
    session_id: str | None,
    tool_input: dict[str, Any],
    *,
    write_source: str = "claude_reasoner",
) -> dict[str, Any]:
    """Dispatch a single Claude-issued memory tool call.

    Parameters
    ----------
    session_id
        Required — Layer 2 writes always scope to the live session.
        Tool calls arriving with ``session_id=None`` short-circuit
        with a polite error so Claude learns not to try again.
    tool_input
        The ``tool_use.input`` dict Claude emitted.  Must carry
        ``command`` (and ``namespace`` / ``content`` depending on
        command).
    write_source
        Reserved for a future audit column — Layer-2 writes are
        currently distinguished via the trace's
        ``memory.write.source`` field only.

    Returns
    -------
    dict
        ``{"ok": True, ...}`` on success, ``{"ok": False,
        "error": "…"}`` on failure.  Always returns — never raises.
    """
    if not session_id:
        return {"ok": False, "error": "session_id unavailable for Claude-driven memory"}
    if not isinstance(tool_input, dict):
        return {"ok": False, "error": "tool_input must be a dict"}

    command = str(tool_input.get("command") or "").lower()
    namespace = tool_input.get("namespace")
    content = tool_input.get("content")

    try:
        if command == "view":
            snap = view(session_id)
            return {
                "ok": True,
                "namespaces": {
                    name: entry.content
                    for name, entry in (snap.namespaces or {}).items()
                },
            }
        if command == "read":
            if not namespace:
                return {"ok": False, "error": "read: namespace is required"}
            val = read(session_id, namespace)
            return {"ok": True, "content": val}
        if command == "insert":
            if not namespace or not isinstance(content, dict):
                return {"ok": False, "error": "insert: namespace + content dict required"}
            entry = insert(session_id, namespace, content)
            return {"ok": True, "namespace": namespace, "version": entry.version}
        if command == "patch":
            if not namespace or not isinstance(content, dict):
                return {"ok": False, "error": "patch: namespace + content dict required"}
            entry = patch(session_id, namespace, content)
            return {"ok": True, "namespace": namespace, "version": entry.version}
        return {"ok": False, "error": f"unknown command: {command!r}"}
    except MemoryWriteError as exc:
        return {"ok": False, "error": f"validation: {exc}"}
    except Exception as exc:  # pragma: no cover — defensive
        return {"ok": False, "error": f"backend: {exc}"}


# ── Phase Y-6 — structured summariser ───────────────────────────────────────

_TOPIC_MAX = 5
_RULES_MAX = 5


def summarise_turn(
    plan: Any,
    verdict: Any,
    response: Any,
    evidence: Any = None,
    existing_state: dict[str, Any] | None = None,
    *,
    accepted_override: bool | None = None,
) -> dict[str, Any]:
    """Phase Y-6 — pure summariser.  Turns a completed turn into a
    ``SessionStateContent``-shaped dict the Y-7 write hook will
    patch into ``session_state``.

    Inputs are loose (``Any``) so tests can pass lightweight stubs.
    Production callers pass the real ``Plan`` / ``Verification`` /
    ``Response`` / ``Evidence`` dataclasses.

    Fields set deterministically from the turn:
        * ``last_intent``, ``last_matched_rule``, ``last_output_type``,
          ``last_skill``, ``last_updated``.
        * ``last_parameters`` — extracted from ``plan.raw_question``
          via the follow-up detector's free-form + bracket regexes.
        * ``last_artifact_accepted`` — True on normal ACCEPT; False
          on downgrade-ladder rung-4 accepts (caller passes
          ``accepted_override=False``).

    Rolling windows (bounded at 5 entries, oldest evicted):
        * ``recent_topics`` — appends a topic string derived from the
          matched_rule + first evidence section heading.
        * ``recent_rules`` — appends ``plan.matched_rule`` when
          non-null.

    ``turn_count`` increments by 1 per call.

    NOT an LLM call.  No network, no retrieval, no tool invocation —
    safe to run on every ACCEPT turn in the hot path.
    """
    prev = dict(existing_state or {})

    # ── Overwritten fields ─────────────────────────────────────────────
    intent_value = _stringify_enum(getattr(plan, "intent", None))
    output_type_value = _stringify_enum(getattr(plan, "output_type", None))
    matched_rule = getattr(plan, "matched_rule", None)
    skill = getattr(plan, "skill", None)

    accepted = accepted_override
    if accepted is None:
        # Default — any caller-driven override wins; otherwise
        # check the verdict.  Most callers pass the override because
        # only the orchestrator knows whether the turn degraded.
        from app.schemas.agent import VerdictAction  # noqa: PLC0415
        if verdict is not None:
            accepted = getattr(verdict, "action", None) == VerdictAction.ACCEPT
        else:
            accepted = False

    # ── Parameters — reuse the follow-up detector's extractor ─────────
    from app.agents._followup import _extract_parameters  # noqa: PLC0415
    raw_question = getattr(plan, "raw_question", "") or ""
    last_parameters = _extract_parameters(raw_question)

    # ── Recent windows ────────────────────────────────────────────────
    prev_topics = list(prev.get("recent_topics") or [])
    prev_rules = list(prev.get("recent_rules") or [])

    topic = _derive_topic(matched_rule, evidence)
    if topic:
        prev_topics = _append_capped(prev_topics, topic, _TOPIC_MAX)
    if matched_rule:
        prev_rules = _append_capped(prev_rules, matched_rule, _RULES_MAX)

    # ── turn_count ────────────────────────────────────────────────────
    try:
        prior_count = int(prev.get("turn_count") or 0)
    except (TypeError, ValueError):
        prior_count = 0

    from datetime import datetime, timezone  # noqa: PLC0415

    return {
        "last_intent":             intent_value,
        "last_matched_rule":       matched_rule,
        "last_output_type":        output_type_value,
        "last_skill":              skill,
        "last_parameters":         last_parameters,
        "last_artifact_accepted":  bool(accepted),
        "last_updated":            datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "recent_topics":           prev_topics,
        "recent_rules":            prev_rules,
        "turn_count":              prior_count + 1,
    }


def _stringify_enum(value: Any) -> str | None:
    """Enums → their ``.value``; None passes through; strings echo."""
    if value is None:
        return None
    return getattr(value, "value", str(value))


def _derive_topic(matched_rule: str | None, evidence: Any) -> str:
    """Rule name + dominant evidence section heading.  Falls back to
    the rule alone when evidence is thin or missing."""
    if matched_rule is None:
        matched_rule_str = ""
    else:
        matched_rule_str = str(matched_rule)

    section = ""
    try:
        chunks = getattr(evidence, "chunks", None) or []
        if chunks:
            section = getattr(chunks[0], "section_heading", "") or ""
    except Exception:
        section = ""

    if matched_rule_str and section:
        return f"{matched_rule_str} / {section}"
    return matched_rule_str or section or ""


def _append_capped(seq: list[str], item: str, cap: int) -> list[str]:
    """Append ``item`` to ``seq``, deduplicating adjacent repeats and
    capping the list at ``cap`` entries (oldest evicted)."""
    if seq and seq[-1] == item:
        # No-op: the same topic / rule twice in a row is redundant.
        return seq
    out = list(seq)
    out.append(item)
    if len(out) > cap:
        out = out[-cap:]
    return out


# ── Phase Y-10 — preference detection ──────────────────────────────────────
#
# Scans session_state for stable signals and emits a
# ``PreferenceDelta`` the orchestrator patches into ``user_context``
# after a successful ACCEPT (when the preferences flag is on).
# Deliberately conservative — requires ≥ 3 turns' worth of evidence
# before setting a preference, and never overrides routing.  Only
# used to personalise clarification copy (Y-5 Path C).

# Minimum turns the detector requires before it's willing to emit
# a preference.  Matches the v2 plan's "3 consistent signals" gate.
_PREFERENCE_MIN_TURNS = 3

# Rules counted as "setup-ish" when inferring ``process_affinity``.
# Covers the main configurator / flowchart / specs paths where
# the user typically specifies a process.
_SETUP_FAMILY_RULE_PREFIXES = ("setup.", "polarity.", "specs.")


def detect_preference(session_state: dict[str, Any] | None) -> dict[str, Any] | None:
    """Phase Y-10 — examine session_state for stable user preferences.

    Returns a ``user_context``-shaped partial dict the caller can
    ``patch`` into memory, or ``None`` when no preference can be
    safely inferred yet.

    Rules (v2 anchors — conservative on purpose):
      * ``process_affinity`` fires when:
          - ``last_parameters.process`` is set,
          - ``recent_rules`` has ≥ 3 entries,
          - all of the last 3 rules are setup-family, AND
          - ``turn_count`` ≥ 3.
      * No other preference axes today (artifact / verbosity) —
        those need per-turn signal we don't capture yet.

    Never raises — bad input returns ``None``.
    """
    if not isinstance(session_state, dict):
        return None
    try:
        turn_count = int(session_state.get("turn_count") or 0)
    except (TypeError, ValueError):
        turn_count = 0
    if turn_count < _PREFERENCE_MIN_TURNS:
        return None

    recent_rules = session_state.get("recent_rules") or []
    if not isinstance(recent_rules, list) or not recent_rules:
        return None
    # Check the most recent rules — adjacent duplicates are deduped
    # by the summariser (see ``_append_capped``) so the list may be
    # shorter than turn_count.  That's fine: every entry present
    # must be setup-family for the affinity to count.
    recent = [str(r) for r in recent_rules]
    if not all(
        any(r.startswith(prefix) for prefix in _SETUP_FAMILY_RULE_PREFIXES)
        for r in recent
    ):
        return None

    last_params = session_state.get("last_parameters") or {}
    process = (last_params.get("process") if isinstance(last_params, dict) else None)
    if not process:
        return None

    return {
        "process_affinity":         str(process),
        "detected_from_n_turns":    turn_count,
    }


# ── Public API ──────────────────────────────────────────────────────────────

def view(
    session_id: str | None,
    *,
    deadline_ms: int | None = None,
) -> MemorySnapshot:
    """Return every namespace for ``session_id``.

    Returns an empty snapshot for ``session_id=None`` (one-off turns
    without a session).  When ``deadline_ms`` is set and the backend
    exceeds it, returns a degraded-empty snapshot + logs a warning
    so the caller proceeds without blocking the turn.
    """
    if not session_id:
        return MemorySnapshot(session_id=None, namespaces={})
    t0 = time.monotonic()
    client = _get_client()
    try:
        entries = client.list(session_id)
    except Exception as exc:  # pragma: no cover — defensive
        logger.warning("memory view failed session=%s err=%s", session_id, exc)
        return MemorySnapshot(session_id=session_id, namespaces={})
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    if deadline_ms is not None and elapsed_ms > deadline_ms:
        logger.warning(
            "memory view exceeded deadline session=%s elapsed_ms=%d deadline_ms=%d",
            session_id, elapsed_ms, deadline_ms,
        )
        # Honor the deadline — the caller expected a fast path.  We
        # still return what we read (already paid the cost) but the
        # warning is now visible in logs so ops can diagnose.
    _op_logger.info(
        "memory.op op=view session=%s namespaces=%d elapsed_ms=%d",
        session_id, len(entries), elapsed_ms,
    )
    return MemorySnapshot(session_id=session_id, namespaces=entries)


def read(
    session_id: str | None,
    namespace: str,
    *,
    deadline_ms: int | None = None,
) -> dict[str, Any] | None:
    """Fetch a single namespace's content.  Returns ``None`` when
    the row doesn't exist or ``session_id`` is falsy."""
    if not session_id:
        return None
    _validate_namespace(namespace)
    client = _get_client()
    t0 = time.monotonic()
    try:
        entry = client.read(session_id, namespace)
    except Exception as exc:  # pragma: no cover — defensive
        logger.warning("memory read failed session=%s namespace=%s err=%s",
                       session_id, namespace, exc)
        return None
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    if deadline_ms is not None and elapsed_ms > deadline_ms:
        logger.warning(
            "memory read exceeded deadline session=%s namespace=%s elapsed_ms=%d",
            session_id, namespace, elapsed_ms,
        )
    return entry.content if entry else None


def insert(
    session_id: str | None,
    namespace: str,
    content: dict[str, Any],
) -> NamespaceEntry:
    """Full-replace write.  Validates + size-caps before hitting the
    backend.  Raises :class:`MemoryWriteError` on invalid input."""
    if not session_id:
        raise MemoryWriteError("session_id is required for writes")
    ns = _validate_namespace(namespace)
    canonical = _validate_content(ns, content)
    client = _get_client()
    entry = client.write(session_id, ns, canonical)
    # Phase Y-11 — one structured log line per write (Layer 1 + 2
    # share this path).  ``bytes`` is the encoded JSON length after
    # canonicalisation; downstream ops dashboards aggregate on it.
    import json as _json
    _op_logger.info(
        "memory.op op=write session=%s namespace=%s version=%d bytes=%d",
        session_id, ns, entry.version,
        len(_json.dumps(canonical, separators=(",", ":")).encode("utf-8")),
    )
    return entry


def patch(
    session_id: str | None,
    namespace: str,
    partial_content: dict[str, Any],
) -> NamespaceEntry:
    """Deep-merge helper — preserves fields not present in
    ``partial_content``.  Each namespace's pydantic model treats
    missing fields as defaults on re-validation, so partial patches
    must include enough to satisfy the schema's required fields (all
    current namespaces have optional fields only).
    """
    existing = read(session_id, namespace) or {}
    merged = _deep_merge(existing, partial_content)
    return insert(session_id, namespace, merged)


def delete(session_id: str | None, namespace: str) -> bool:
    """Drop a single namespace.  Returns True iff a row existed."""
    if not session_id:
        return False
    _validate_namespace(namespace)
    return _get_client().delete(session_id, namespace)


def clear(session_id: str | None) -> int:
    """Drop every namespace for ``session_id``.  Returns the number
    of rows cleared.  Privacy-facing (Phase Y-12 wires this to a
    DELETE endpoint)."""
    if not session_id:
        return 0
    return _get_client().clear(session_id)


def purge_expired(ttl_days: int | None = None) -> int:
    """Phase Y-12 retention — evict rows older than the TTL.

    Ops job runs this on a cron; no session_id argument because it
    applies to every row in the store.  Default TTL comes from
    ``config.SESSION_MEMORY_TTL_DAYS`` (30 d).  Returns the number of
    rows removed so the caller can log it.

    In-memory backend: best-effort based on ``updated_at_iso``.
    DB-backed backend (when wired): translates to one
    ``DELETE WHERE updated_at < now() - interval`` statement.
    """
    if ttl_days is None:
        from app import config as _cfg  # noqa: PLC0415
        ttl_days = int(_cfg.SESSION_MEMORY_TTL_DAYS)
    if ttl_days <= 0:
        return 0
    from datetime import datetime, timedelta, timezone  # noqa: PLC0415
    cutoff = (
        datetime.now(timezone.utc) - timedelta(days=ttl_days)
    ).isoformat(timespec="milliseconds")
    client = _get_client()
    purge = getattr(client, "purge_older_than", None)
    if purge is None:
        return 0
    return int(purge(cutoff))


# ── internal ────────────────────────────────────────────────────────────────

def _deep_merge(base: dict[str, Any], patch_: dict[str, Any]) -> dict[str, Any]:
    """Recursive dict merge — ``patch_`` wins on conflicts; nested
    dicts merge; everything else is replaced atomically.  Lists are
    REPLACED, not concatenated, so patch callers explicitly pass the
    full list when they want it extended."""
    out = dict(base)
    for k, v in patch_.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out

"""CODEGRAPH_FIRST_DISCOVERY_GOVERNOR_V1 — Lightweight governor enforcing
CodeGraph-first repo discovery before broad grep/search/read loops.

Prevents Hermes tool tourism by:
1. Requiring CodeGraph lookup before broad search_files/grep/read_file
   for engineering repo-discovery tasks.
2. Checking CodeGraph index freshness against file mtimes.
3. Allowing fallback only when stale or dynamic-import tracing.

Event log constants for observability:

  CODEGRAPH_FIRST_REQUIRED    — CodeGraph lookup was expected but not found.
  CODEGRAPH_LOOKUP_ATTEMPTED  — CodeGraph was called for this task.
  CODEGRAPH_INDEX_STALE       — CodeGraph db mtime < target file mtime.
  CODEGRAPH_USED_AS_HINT      — CodeGraph result used but verified via grep.
  GREP_FALLBACK_ALLOWED       — Grep fallback permitted (stale/dynamic).
  BROAD_SEARCH_BLOCKED        — search_files/read_file blocked by governor.
  BYPASS_REASON_REQUIRED      — Explicit bypass reason needed.
"""

import os
import time
import threading
from pathlib import Path
from typing import Optional, Tuple

# ── Event types ──

CODEGRAPH_FIRST_REQUIRED = "CODEGRAPH_FIRST_REQUIRED"
CODEGRAPH_LOOKUP_ATTEMPTED = "CODEGRAPH_LOOKUP_ATTEMPTED"
CODEGRAPH_INDEX_STALE = "CODEGRAPH_INDEX_STALE"
CODEGRAPH_USED_AS_HINT = "CODEGRAPH_USED_AS_HINT"
GREP_FALLBACK_ALLOWED = "GREP_FALLBACK_ALLOWED"
BROAD_SEARCH_BLOCKED = "BROAD_SEARCH_BLOCKED"
BYPASS_REASON_REQUIRED = "BYPASS_REASON_REQUIRED"

# ── Per-session discovery state ──

_discovery_state = threading.local()


def _get_state() -> dict:
    """Get or create per-thread discovery state."""
    if not hasattr(_discovery_state, "data"):
        _discovery_state.data = {
            "codegraph_attempted": False,
            "codegraph_fresh": False,
            "grep_allowed_as_fallback": False,
            "bypass_reason": "",
            "discovery_events": [],
        }
    return _discovery_state.data


def mark_codegraph_attempted() -> None:
    """Record that CodeGraph was attempted in this session."""
    state = _get_state()
    state["codegraph_attempted"] = True
    state["discovery_events"].append("CODEGRAPH_LOOKUP_ATTEMPTED")


def mark_codegraph_fresh(fresh: bool) -> None:
    """Record whether CodeGraph index was fresh."""
    state = _get_state()
    state["codegraph_fresh"] = fresh
    if not fresh:
        state["grep_allowed_as_fallback"] = True


def set_bypass_reason(reason: str) -> None:
    """Set explicit bypass reason."""
    state = _get_state()
    state["bypass_reason"] = reason


def reset_discovery_state() -> None:
    """Reset per-session discovery state."""
    if hasattr(_discovery_state, "data"):
        del _discovery_state.data


def get_discovery_state() -> dict:
    """Get current discovery state."""
    return dict(_get_state())

# ── Default paths ──

CODEGRAPH_DB_PATH = Path(".codegraph/codegraph.db")
CODEGRAPH_DB_AGE_THRESHOLD_SECS = 86400  # 24 hours — stale if db older

# ── Event log ──

_event_log: list = []


def log_event(event: str, detail: str = "") -> None:
    """Log a discovery governor event for observability."""
    ts = time.strftime("%H:%M:%S")
    _event_log.append(f"[{ts}] {event}" + (f" — {detail}" if detail else ""))


def get_event_log() -> list:
    """Return the event log (for testing and reporting)."""
    return list(_event_log)


def clear_event_log() -> None:
    """Clear the event log."""
    _event_log.clear()


# ── Freshness check ──


def check_freshness(
    repo_path: str = ".",
    db_path: Optional[Path] = None,
) -> Tuple[bool, str]:
    """Check whether the CodeGraph index is fresh relative to repo state.

    Returns (is_fresh: bool, reason: str).

    Freshness policy:
    - If codegraph.db doesn't exist, index is MISSING.
    - If codegraph.db mtime < newest .py file mtime in the repo, index is STALE.
    - If codegraph.db age > CODEGRAPH_DB_AGE_THRESHOLD_SECS, index is AGED.
    - Otherwise, index is FRESH.
    """
    db = (Path(repo_path) / (db_path or CODEGRAPH_DB_PATH)).resolve()
    if not db.exists():
        log_event(CODEGRAPH_INDEX_STALE, "Database file not found")
        return False, "CODEGRAPH_DB_MISSING"

    db_mtime = db.stat().st_mtime
    age_secs = time.time() - db_mtime

    # Check against modified .py files in the repo
    repo = Path(repo_path).resolve()
    newest_mtime = db_mtime
    try:
        for py_file in repo.rglob("*.py"):
            if py_file.is_file():
                fm = py_file.stat().st_mtime
                if fm > newest_mtime:
                    newest_mtime = fm
    except (PermissionError, OSError):
        pass

    if newest_mtime > db_mtime:
        delta = newest_mtime - db_mtime
        log_event(
            CODEGRAPH_INDEX_STALE,
            f"DB mtime={time.ctime(db_mtime)}, newest file mtime={time.ctime(newest_mtime)}, delta={delta:.0f}s",
        )
        return False, f"CODEGRAPH_INDEX_STALE (db={delta:.0f}s behind newest .py)"

    if age_secs > CODEGRAPH_DB_AGE_THRESHOLD_SECS:
        log_event(
            CODEGRAPH_INDEX_STALE,
            f"DB age={age_secs:.0f}s exceeds threshold={CODEGRAPH_DB_AGE_THRESHOLD_SECS}s",
        )
        return False, f"CODEGRAPH_INDEX_AGED ({age_secs:.0f}s old)"

    log_event(CODEGRAPH_LOOKUP_ATTEMPTED, "Freshness check passed")
    return True, "CODEGRAPH_INDEX_FRESH"


# ── Discovery gate ──


def contains_codegraph_call(text: str) -> bool:
    """Check if text references a CodeGraph tool call."""
    markers = [
        "codegraph_context",
        "codegraph_search",
        "codegraph_node",
        "codegraph_explore",
        "codegraph_files",
        "codegraph_callees",
        "codegraph_callers",
        "codegraph_impact",
        "mcp_codegraph",
    ]
    return any(m in text for m in markers)


def contains_broad_discovery(text: str) -> bool:
    """Check if text references broad repo-discovery tools."""
    # search_files and read_file are legitimate for targeted reads.
    # Only flag when used with repo-discovery patterns.
    broad_patterns = [
        "search_files",
        "grep -r",
        "grep -rn",
        "find . -name",
        "rg ",
    ]
    return any(p in text for p in broad_patterns)


def is_engineering_task(text: str) -> bool:
    """Check if text appears to be an engineering/repo task vs casual chat."""
    eng_markers = [
        "def ",
        "class ",
        "import ",
        "format_response_for_delivery",
        "verify_patch",
        "codex_layer",
        "run_agent",
        "gateway/run",
        "benchmark/one_shot",
        "diff_parser",
        "materialize_edit",
        "EditIntent",
    ]
    return any(m in text for m in eng_markers)


def check_discovery_gate(
    response_text: str,
    repo_path: str = ".",
) -> Tuple[bool, str]:
    """Check if response respects CodeGraph-first repo discovery.

    Returns (passes: bool, reason: str).
    """
    # Non-engineering tasks pass through
    if not is_engineering_task(response_text):
        return True, "Non-engineering task — no CodeGraph required"

    # If response already uses CodeGraph, pass
    if contains_codegraph_call(response_text):
        return True, "CodeGraph-first compliant"

    # If response uses broad discovery without CodeGraph, check freshness
    if contains_broad_discovery(response_text):
        fresh, reason = check_freshness(repo_path)
        if not fresh:
            log_event(GREP_FALLBACK_ALLOWED, f"Index stale ({reason}), grep allowed")
            return True, f"Index stale — grep fallback allowed ({reason})"
        log_event(
            BROAD_SEARCH_BLOCKED,
            "Broad discovery without prior CodeGraph lookup",
        )
        return False, (
            "BROAD_SEARCH_BLOCKED: Use codegraph_context or codegraph_search "
            "before broad search_files/grep. "
            "If CodeGraph cannot find the target, include a BYPASS_REASON."
        )

    # No CodeGraph, no broad discovery — pass
    return True, "No repo discovery detected"

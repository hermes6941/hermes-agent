"""Execution Economy Governor — prevents discovery/tool thrashing.

For known-path control-plane tasks, enforces hard budgets:

    - max investigation tool calls: 12
    - max failed discovery calls: 2
    - max repeated reads of same file: 2
    - max broad grep/find: 0 unless architecture index misses
    - max Codex PRESHIM attempts: 1 normal + 1 retry
    - max wall time: configurable, default 600s
    - max test reruns without code change: 1

If budget exceeded: STOP_DISCOVERY, return PARTIAL with exact next target.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Optional

logger = logging.getLogger(__name__)

# ── Default budgets ──────────────────────────────────────────────────────

DEFAULT_MAX_INVESTIGATION_TOOL_CALLS = 12
DEFAULT_MAX_FAILED_DISCOVERY = 2
DEFAULT_MAX_REPEATED_READS = 2
DEFAULT_MAX_BROAD_SEARCH = 0  # Forbidden on index hit
DEFAULT_MAX_CODEX_ATTEMPTS = 2  # 1 normal + 1 retry
DEFAULT_MAX_WALL_TIME = 600  # seconds
DEFAULT_MAX_TEST_RERUNS_NO_CHANGE = 1


# ── Constants ─────────────────────────────────────────────────────────────

class StopDiscoveryReason(Enum):
    """Why discovery was stopped."""
    NONE = auto()
    INVESTIGATION_TOOL_LIMIT = auto()
    FAILED_DISCOVERY_LIMIT = auto()
    REPEATED_READ_LIMIT = auto()
    BROAD_SEARCH_BLOCKED = auto()
    CODEX_FAILED = auto()
    WALL_TIME_EXCEEDED = auto()
    TEST_RERUN_LIMIT = auto()
    USER_REQUESTED = auto()


# ── Ledger ────────────────────────────────────────────────────────────────

@dataclass
class EconomyLedger:
    """Tracks tool call budgets for one task."""
    # Budget
    max_investigation_tool_calls: int = DEFAULT_MAX_INVESTIGATION_TOOL_CALLS
    max_failed_discovery: int = DEFAULT_MAX_FAILED_DISCOVERY
    max_repeated_reads: int = DEFAULT_MAX_REPEATED_READS
    max_broad_search: int = DEFAULT_MAX_BROAD_SEARCH
    max_codex_attempts: int = DEFAULT_MAX_CODEX_ATTEMPTS
    max_wall_time: int = DEFAULT_MAX_WALL_TIME
    max_test_reruns_no_change: int = DEFAULT_MAX_TEST_RERUNS_NO_CHANGE

    # Actuals
    total_tool_calls: int = 0
    investigation_tool_calls: int = 0
    failed_discovery_calls: int = 0
    repeated_file_reads: dict[str, int] = field(default_factory=dict)
    broad_searches_used: int = 0
    codex_attempts: int = 0
    test_reruns_no_change: int = 0
    start_time: float = field(default_factory=time.monotonic)
    end_time: Optional[float] = None

    # State
    stop_discovery_triggered: bool = False
    stop_reason: StopDiscoveryReason = StopDiscoveryReason.NONE

    def wall_time(self) -> float:
        end = self.end_time or time.monotonic()
        return end - self.start_time

    def budget_exceeded(self) -> bool:
        return self.stop_discovery_triggered

    def mark_stop(self, reason: StopDiscoveryReason) -> None:
        self.stop_discovery_triggered = True
        self.stop_reason = reason
        self.end_time = time.monotonic()

    def record_read(self, file_path: str) -> None:
        self.total_tool_calls += 1
        self.investigation_tool_calls += 1
        self.repeated_file_reads[file_path] = self.repeated_file_reads.get(file_path, 0) + 1

    def record_failed_discovery(self) -> None:
        self.total_tool_calls += 1
        self.failed_discovery_calls += 1

    def record_broad_search(self) -> None:
        self.total_tool_calls += 1
        self.broad_searches_used += 1

    def record_codex_attempt(self) -> None:
        self.codex_attempts += 1

    def record_test_rerun(self) -> None:
        self.test_reruns_no_change += 1

    def as_dict(self) -> dict:
        return {
            "wall_time_seconds": round(self.wall_time(), 1),
            "total_tool_calls": self.total_tool_calls,
            "investigation_tool_calls": self.investigation_tool_calls,
            "failed_discovery_calls": self.failed_discovery_calls,
            "repeated_file_reads": dict(self.repeated_file_reads),
            "broad_searches_used": self.broad_searches_used,
            "codex_attempts": self.codex_attempts,
            "test_reruns_no_change": self.test_reruns_no_change,
            "budget_exceeded": self.budget_exceeded(),
            "stop_reason": self.stop_reason.name,
        }


# ── Governor State (thread-local) ────────────────────────────────────────

_economy_tls = threading.local()


def _ledger_state() -> EconomyLedger | None:
    """Get the current task's EconomyLedger, or None if not initialized."""
    return getattr(_economy_tls, "_economy_ledger", None)


def init_ledger(**overrides) -> EconomyLedger:
    """Initialize a fresh EconomyLedger for the current task.
    
    Accepts overrides for any budget parameter.
    """
    ledger = EconomyLedger(**{
        k: v for k, v in overrides.items()
        if hasattr(EconomyLedger, k) and not k.startswith("_")
    })
    _economy_tls._economy_ledger = ledger
    return ledger


def reset_ledger() -> None:
    """Reset ledger state (called at task boundary)."""
    if hasattr(_economy_tls, "_economy_ledger"):
        del _economy_tls._economy_ledger


def get_ledger() -> EconomyLedger | None:
    """Get current ledger (returns None if not initialized)."""
    return _ledger_state()


# ── Enforcement ──────────────────────────────────────────────────────────


def check_investigation_budget() -> tuple[bool, str]:
    """Check if investigation can continue.
    
    Returns (allowed: bool, message: str).
    If budget exceeded, marks STOP_DISCOVERY.
    """
    # Use _ledger_state to avoid auto-creating — if no explicit ledger
    # exists, no budget to enforce.
    ledger = _ledger_state()
    if ledger is None:
        return True, ""

    if ledger.stop_discovery_triggered:
        return False, f"STOP_DISCOVERY already triggered: {ledger.stop_reason.name}"

    # Check wall time
    if time.monotonic() - ledger.start_time > ledger.max_wall_time:
        ledger.mark_stop(StopDiscoveryReason.WALL_TIME_EXCEEDED)
        return False, (
            f"STOP_DISCOVERY: wall time {ledger.wall_time():.0f}s "
            f"exceeded budget {ledger.max_wall_time}s"
        )

    # Check investigation tool calls
    if ledger.investigation_tool_calls >= ledger.max_investigation_tool_calls:
        ledger.mark_stop(StopDiscoveryReason.INVESTIGATION_TOOL_LIMIT)
        return False, (
            f"STOP_DISCOVERY: investigation calls "
            f"{ledger.investigation_tool_calls}/{ledger.max_investigation_tool_calls}"
        )

    # Check failed discovery
    if ledger.failed_discovery_calls >= ledger.max_failed_discovery:
        ledger.mark_stop(StopDiscoveryReason.FAILED_DISCOVERY_LIMIT)
        return False, (
            f"STOP_DISCOVERY: failed discovery "
            f"{ledger.failed_discovery_calls}/{ledger.max_failed_discovery}"
        )

    # Check repeated reads
    for path, count in ledger.repeated_file_reads.items():
        if count >= ledger.max_repeated_reads:
            ledger.mark_stop(StopDiscoveryReason.REPEATED_READ_LIMIT)
            return False, (
                f"STOP_DISCOVERY: repeated read of {path} "
                f"{count}/{ledger.max_repeated_reads}"
            )

    # Check broad searches
    if ledger.broad_searches_used >= ledger.max_broad_search:
        ledger.mark_stop(StopDiscoveryReason.BROAD_SEARCH_BLOCKED)
        return False, (
            f"STOP_DISCOVERY: broad search "
            f"{ledger.broad_searches_used}/{ledger.max_broad_search}"
        )

    # Check Codex attempts
    if ledger.codex_attempts >= ledger.max_codex_attempts:
        ledger.mark_stop(StopDiscoveryReason.CODEX_FAILED)
        return False, (
            f"STOP_DISCOVERY: Codex attempts "
            f"{ledger.codex_attempts}/{ledger.max_codex_attempts}"
        )

    # Check test reruns
    if ledger.test_reruns_no_change >= ledger.max_test_reruns_no_change:
        ledger.mark_stop(StopDiscoveryReason.TEST_RERUN_LIMIT)
        return False, (
            f"STOP_DISCOVERY: test reruns without change "
            f"{ledger.test_reruns_no_change}/{ledger.max_test_reruns_no_change}"
        )

    return True, ""


def check_thrash_detection() -> tuple[bool, str]:
    """Check thrash detection triggers.
    
    Returns (allowed: bool, message: str).
    Unlike budget checks, these are triggered by specific patterns.
    """
    ledger = _ledger_state()
    if ledger is None:
        return True, ""

    if ledger.stop_discovery_triggered:
        return False, f"Already stopped: {ledger.stop_reason.name}"

    # 2 DISCOVERY_BUDGET_EXCEEDED errors = stop
    # This is checked via failed_discovery_calls

    # 3 tool calls targeting same file without patch decision
    for path, count in ledger.repeated_file_reads.items():
        if count >= 3:
            ledger.mark_stop(StopDiscoveryReason.REPEATED_READ_LIMIT)
            return False, (
                f"THRASH_DETECTED: {count} reads of {path} "
                f"without patch decision"
            )

    # 5 investigation calls with no narrowed hypothesis
    if ledger.investigation_tool_calls >= 5 and ledger.failed_discovery_calls >= 2:
        ledger.mark_stop(StopDiscoveryReason.FAILED_DISCOVERY_LIMIT)
        return False, (
            f"THRASH_DETECTED: {ledger.investigation_tool_calls} "
            f"investigation calls with {ledger.failed_discovery_calls} failures"
        )

    return True, ""


def format_economy_section() -> str:
    """Format the Execution Economy section for final reports."""
    ledger = _ledger_state()
    if ledger is None:
        return ""
    
    exceeded = ledger.budget_exceeded()
    status = "EXCEEDED ❌" if exceeded else "WITHIN_BUDGET ✅"
    
    lines = [
        "**Execution Economy:**",
        "",
        f"| Metric | Value | Budget |",
        f"|--------|-------|--------|",
        f"| Wall time | {ledger.wall_time():.0f}s | {ledger.max_wall_time}s |",
        f"| Total tool calls | {ledger.total_tool_calls} | — |",
        f"| Investigation calls | {ledger.investigation_tool_calls} | ≤{ledger.max_investigation_tool_calls} |",
        f"| Failed discovery | {ledger.failed_discovery_calls} | ≤{ledger.max_failed_discovery} |",
        f"| Repeated file reads | {len(ledger.repeated_file_reads)} files | ≤{ledger.max_repeated_reads} per file |",
        f"| Broad searches | {ledger.broad_searches_used} | ≤{ledger.max_broad_search} |",
        f"| Codex PRESHIM attempts | {ledger.codex_attempts} | ≤{ledger.max_codex_attempts} |",
        f"| Test reruns (no change) | {ledger.test_reruns_no_change} | ≤{ledger.max_test_reruns_no_change} |",
        f"| Status | {status} | — |",
        "",
    ]
    
    if exceeded:
        lines.append(f"⚠️ Budget exceeded: {ledger.stop_reason.name}")
        lines.append("")
        lines.append("**Final status: PARTIAL** — economy budget exceeded.")
        lines.append("")
    
    return "\n".join(lines)

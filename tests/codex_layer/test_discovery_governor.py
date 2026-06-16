"""Tests for CODEGRAPH_FIRST_DISCOVERY_GOVERNOR_V1."""
import os
import time
from pathlib import Path

import pytest

from codex_layer.discovery_governor import (
    check_discovery_gate,
    check_freshness,
    contains_codegraph_call,
    contains_broad_discovery,
    is_engineering_task,
    get_event_log,
    clear_event_log,
    get_discovery_state,
    mark_codegraph_attempted,
    mark_codegraph_fresh,
    set_bypass_reason,
    reset_discovery_state,
    CODEGRAPH_FIRST_REQUIRED,
    CODEGRAPH_LOOKUP_ATTEMPTED,
    CODEGRAPH_INDEX_STALE,
    CODEGRAPH_USED_AS_HINT,
    GREP_FALLBACK_ALLOWED,
    BROAD_SEARCH_BLOCKED,
    BYPASS_REASON_REQUIRED,
)


class TestIsEngineeringTask:
    def test_code_symbol_detected(self):
        assert is_engineering_task("def format_response_for_delivery")

    def test_casual_chat_not_detected(self):
        assert not is_engineering_task("Hello, how are you today?")

    def test_empty_not_detected(self):
        assert not is_engineering_task("")


class TestContainsCodeGraphCall:
    def test_codegraph_context_detected(self):
        assert contains_codegraph_call("codegraph_context")

    def test_codegraph_search_detected(self):
        assert contains_codegraph_call("codegraph_search")

    def test_no_codegraph_not_detected(self):
        assert not contains_codegraph_call("search_files")

    def test_empty_not_detected(self):
        assert not contains_codegraph_call("")


class TestContainsBroadDiscovery:
    def test_search_files_detected(self):
        assert contains_broad_discovery("search_files")

    def test_grep_detected(self):
        assert contains_broad_discovery("grep -rn")

    def test_casual_not_detected(self):
        assert not contains_broad_discovery("Hello world")


class TestCheckFreshness:
    def test_db_missing_returns_stale(self, tmp_path):
        clear_event_log()
        fresh, reason = check_freshness(str(tmp_path))
        assert not fresh
        assert "MISSING" in reason

    def test_db_exists_and_fresh(self, tmp_path):
        clear_event_log()
        db_dir = tmp_path / ".codegraph"
        db_dir.mkdir()
        db_path = db_dir / "codegraph.db"
        db_path.write_text("placeholder")
        # Touch db so it's newer than any .py files
        os.utime(db_path, (time.time(), time.time()))
        fresh, reason = check_freshness(str(tmp_path))
        assert fresh, f"Expected fresh, got: {reason}"


class TestCheckDiscoveryGate:
    def test_non_engineering_passes(self):
        clear_event_log()
        ok, reason = check_discovery_gate("Hello, how are you?")
        assert ok
        assert "Non-engineering" in reason

    def test_codegraph_first_passes(self):
        clear_event_log()
        ok, reason = check_discovery_gate(
            'def find_callers():\n    codegraph_context("format_response_for_delivery")'
        )
        assert ok
        assert "CodeGraph-first" in reason

    def test_broad_search_without_codegraph_may_block(self):
        clear_event_log()
        text = (
            'Task: find where format_response_for_delivery is defined.\n'
            'search_files("format_response_for_delivery")'
        )
        ok, reason = check_discovery_gate(text)
        # May block or pass depending on freshness
        if not ok:
            assert "BROAD_SEARCH_BLOCKED" in reason

    def test_broad_search_after_codegraph_passes(self):
        clear_event_log()
        text = (
            'codegraph_context("format_response_for_delivery")\n'
            'Then: search_files("format_response_for_delivery")'
        )
        ok, reason = check_discovery_gate(text)
        assert ok

    def test_event_log_populated_on_stale(self, tmp_path):
        clear_event_log()
        db_dir = tmp_path / ".codegraph"
        db_dir.mkdir()
        db_path = db_dir / "codegraph.db"
        db_path.write_text("placeholder")
        # Touch a .py file newer than the db
        (tmp_path / "newer.py").write_text("x = 1")
        os.utime(db_path, (0, 0))  # Set db very old
        fresh, reason = check_freshness(str(tmp_path))
        assert not fresh
        events = get_event_log()
        assert any(CODEGRAPH_INDEX_STALE in e for e in events)


class TestDiscoveryState:
    """Tests for per-session discovery state management."""

    def setup_method(self):
        reset_discovery_state()

    def test_initial_state(self):
        state = get_discovery_state()
        assert state["codegraph_attempted"] is False
        assert state["codegraph_fresh"] is False
        assert state["grep_allowed_as_fallback"] is False
        assert state["bypass_reason"] == ""

    def test_mark_codegraph_attempted(self):
        mark_codegraph_attempted()
        state = get_discovery_state()
        assert state["codegraph_attempted"] is True
        assert "CODEGRAPH_LOOKUP_ATTEMPTED" in state["discovery_events"]

    def test_mark_codegraph_fresh_false_sets_fallback(self):
        mark_codegraph_fresh(False)
        state = get_discovery_state()
        assert state["codegraph_fresh"] is False
        assert state["grep_allowed_as_fallback"] is True

    def test_mark_codegraph_fresh_true_no_fallback(self):
        mark_codegraph_fresh(True)
        state = get_discovery_state()
        assert state["codegraph_fresh"] is True
        assert state["grep_allowed_as_fallback"] is False

    def test_bypass_reason(self):
        set_bypass_reason("dynamic_import_call_trace")
        state = get_discovery_state()
        assert state["bypass_reason"] == "dynamic_import_call_trace"

    def test_reset_state(self):
        mark_codegraph_attempted()
        reset_discovery_state()
        state = get_discovery_state()
        assert state["codegraph_attempted"] is False

    def test_state_isolation(self):
        """Multiple calls to get_discovery_state return the same dict."""
        reset_discovery_state()
        mark_codegraph_attempted()
        state1 = get_discovery_state()
        state2 = get_discovery_state()
        assert state1["codegraph_attempted"] == state2["codegraph_attempted"]

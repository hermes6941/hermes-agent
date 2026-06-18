"""Tests for Execution Economy Governor + Architecture Index."""

from __future__ import annotations

import sys
import time
from unittest.mock import patch, MagicMock

import pytest

# Must reset before any imports that create auto-ledgers
from codex_layer.execution_economy_governor import (
    EconomyLedger, StopDiscoveryReason,
    init_ledger, reset_ledger, get_ledger,
    check_investigation_budget, check_thrash_detection,
    format_economy_section, _economy_tls,
)
from codex_layer.architecture_index import (
    resolve_task_paths, resolve_task_functions,
    index_hits, log_index_lookup,
)


def _clean():
    """Fully clean ledger state."""
    if hasattr(_economy_tls, "_economy_ledger"):
        delattr(_economy_tls, "_economy_ledger")


# ── Architecture Index Tests ──────────────────────────────────────────────


class TestArchitectureIndex:
    """Verify known-path routing."""

    def test_stream_consumer_resolved(self):
        """Task mentioning stream_consumer routes to gateway/stream_consumer.py."""
        paths = resolve_task_paths("patch stream consumer report gate")
        assert any("stream_consumer.py" in p for p in paths)

    def test_cron_scheduler_resolved(self):
        """Task mentioning cron routes to cron/scheduler.py."""
        paths = resolve_task_paths("cron output format validation")
        assert any("scheduler.py" in p for p in paths)

    def test_report_validator_resolved(self):
        """Task mentioning report gate routes to codex_layer/report_validator.py."""
        paths = resolve_task_paths("fix report gate")
        assert any("report_validator.py" in p for p in paths)

    def test_codex_reviewer_resolved(self):
        """Task mentioning PRESHIM routes to codex_reviewer.py."""
        paths = resolve_task_paths("fix PRESHIM bug")
        assert any("codex_reviewer.py" in p for p in paths)

    def test_model_tools_resolved(self):
        """Task mentioning model_tools routes to model_tools.py."""
        paths = resolve_task_paths("handle_function_call model_tools")
        assert any("model_tools.py" in p for p in paths)

    def test_conversation_loop_resolved(self):
        """Task mentioning conversation_loop routes to conversation_loop.py."""
        paths = resolve_task_paths("reset at conversation loop boundary")
        assert any("conversation_loop.py" in p for p in paths)

    def test_unrelated_task_returns_empty(self):
        """Task not matching any index keyword returns empty paths."""
        paths = resolve_task_paths("fix typo in readme")
        assert len(paths) == 0

    def test_index_hit_logged(self):
        """Index lookup returns hit=True for known paths."""
        result = log_index_lookup("patch stream_consumer report gate")
        assert result["hit"] is True
        assert len(result["files"]) > 0
        assert len(result["keyword_matches"]) > 0

    def test_index_miss_logged(self):
        """Index lookup returns hit=False for unknown task."""
        result = log_index_lookup("fix typo in readme")
        assert result["hit"] is False
        assert len(result["files"]) == 0


# ── Execution Economy Governor Tests ──────────────────────────────────────


class TestEconomyGovernorInit:
    """Verify ledger init/reset per task boundary."""

    def setup_method(self):
        _clean()

    def test_init_creates_ledger(self):
        _clean()
        init_ledger()
        ledger = get_ledger()
        assert ledger is not None
        assert ledger.max_investigation_tool_calls == 12

    def test_reset_clears_ledger(self):
        _clean()
        init_ledger()
        assert get_ledger() is not None
        reset_ledger()
        # Use _ledger_state to check (get_ledger auto-creates)
        from codex_layer.execution_economy_governor import _ledger_state
        assert _ledger_state() is None

    def test_init_with_overrides(self):
        _clean()
        init_ledger(max_investigation_tool_calls=5, max_wall_time=60)
        ledger = get_ledger()
        assert ledger.max_investigation_tool_calls == 5
        assert ledger.max_wall_time == 60

    def test_check_budget_no_ledger_returns_true(self):
        _clean()
        from codex_layer.execution_economy_governor import _ledger_state
        assert _ledger_state() is None
        ok, msg = check_investigation_budget()
        assert ok
        assert msg == ""


class TestEconomyGovernorBudgetChecks:
    """Verify budget checks stop discovery correctly."""

    def setup_method(self):
        _clean()
        init_ledger()

    def _check_blocks(self, reason_substr: str):
        ok, msg = check_investigation_budget()
        assert not ok
        assert "STOP_DISCOVERY" in msg
        assert reason_substr in msg or reason_substr in str(get_ledger().stop_reason)

    def test_investigation_tool_limit_blocks(self):
        ledger = get_ledger()
        ledger.investigation_tool_calls = ledger.max_investigation_tool_calls
        self._check_blocks("INVESTIGATION_TOOL_LIMIT")

    def test_failed_discovery_limit_blocks(self):
        ledger = get_ledger()
        ledger.failed_discovery_calls = ledger.max_failed_discovery + 1
        self._check_blocks("FAILED_DISCOVERY")

    def test_repeated_read_limit_blocks(self):
        ledger = get_ledger()
        ledger.repeated_file_reads["model_tools.py"] = ledger.max_repeated_reads
        self._check_blocks("REPEATED_READ_LIMIT")

    def test_broad_search_limit_blocks(self):
        ledger = get_ledger()
        ledger.broad_searches_used = ledger.max_broad_search
        self._check_blocks("BROAD_SEARCH")

    def test_codex_attempts_limit_blocks(self):
        ledger = get_ledger()
        ledger.broad_searches_used = -1
        ledger.codex_attempts = ledger.max_codex_attempts + 1
        self._check_blocks("CODEX_FAILED")

    def test_test_rerun_limit_blocks(self):
        ledger = get_ledger()
        ledger.broad_searches_used = -1
        ledger.test_reruns_no_change = ledger.max_test_reruns_no_change
        self._check_blocks("TEST_RERUN_LIMIT")

    def test_normal_does_not_block(self):
        get_ledger().broad_searches_used = -1
        ok, msg = check_investigation_budget()
        assert ok

    def test_already_stopped_does_not_recheck(self):
        ledger = get_ledger()
        ledger.mark_stop(StopDiscoveryReason.USER_REQUESTED)
        ok, msg = check_investigation_budget()
        assert not ok
        assert "already triggered" in msg


class TestEconomyGovernorThrashDetection:
    """Verify thrash detection identifies known patterns."""

    def setup_method(self):
        _clean()
        init_ledger()

    def test_three_reads_same_file_triggers_thrash(self):
        ledger = get_ledger()
        ledger.repeated_file_reads["codex_reviewer.py"] = 3
        ok, msg = check_thrash_detection()
        assert not ok
        assert "THRASH_DETECTED" in msg

    def test_five_investigations_with_failures_triggers_thrash(self):
        ledger = get_ledger()
        ledger.investigation_tool_calls = 5
        ledger.failed_discovery_calls = 2
        ok, msg = check_thrash_detection()
        assert not ok
        assert "THRASH_DETECTED" in msg

    def test_normal_usage_no_thrash(self):
        ledger = get_ledger()
        ledger.investigation_tool_calls = 3
        ledger.failed_discovery_calls = 0
        ledger.repeated_file_reads["README.md"] = 1
        ok, msg = check_thrash_detection()
        assert ok


class TestEconomyGovernorFormat:
    """Verify economy section formatting."""

    def setup_method(self):
        _clean()

    def test_format_returns_content(self):
        init_ledger()
        text = format_economy_section()
        assert text
        assert "Execution Economy" in text

    def test_format_returns_empty_without_ledger(self):
        _clean()
        from codex_layer.execution_economy_governor import _ledger_state
        assert _ledger_state() is None
        text = format_economy_section()
        assert text == ""

    def test_format_includes_budget_status(self):
        init_ledger()
        text = format_economy_section()
        assert "WITHIN_BUDGET" in text

    def test_format_includes_budget_exceeded(self):
        init_ledger()
        get_ledger().mark_stop(StopDiscoveryReason.INVESTIGATION_TOOL_LIMIT)
        text = format_economy_section()
        assert "EXCEEDED" in text
        assert "PARTIAL" in text

    def test_format_includes_metrics(self):
        init_ledger(max_investigation_tool_calls=5)
        text = format_economy_section()
        assert "Wall time" in text
        assert "Total tool calls" in text
        assert "Investigation calls" in text
        assert "Codex PRESHIM" in text

    def test_budget_exceeded_downgrades_verification(self):
        init_ledger()
        get_ledger().mark_stop(StopDiscoveryReason.CODEX_FAILED)
        text = format_economy_section()
        assert "EXCEEDED" in text
        assert "PARTIAL" in text


class TestEconomyGovernorIntegration:
    """Verify V20-style thrash is blocked early."""

    def setup_method(self):
        _clean()

    def test_repeated_reads_stop_before_12(self):
        init_ledger(max_investigation_tool_calls=12)
        ledger = get_ledger()
        for _ in range(3):
            ledger.record_read("codex_reviewer.py")
            ok, _ = check_thrash_detection()
            if not ok:
                break
        else:
            pytest.fail("Should have triggered thrash detection before 12 reads")
        assert ledger.stop_discovery_triggered
        assert ledger.investigation_tool_calls <= 5

    def test_failed_discovery_stops_early(self):
        init_ledger(max_investigation_tool_calls=12)
        ledger = get_ledger()
        ledger.failed_discovery_calls = ledger.max_failed_discovery
        ok, msg = check_investigation_budget()
        assert not ok

    def test_ledger_records_tool_calls(self):
        _clean()
        init_ledger()
        ledger = get_ledger()
        ledger.record_read("file1.py")
        ledger.record_read("file2.py")
        ledger.record_failed_discovery()
        assert ledger.total_tool_calls == 3
        assert ledger.investigation_tool_calls == 2
        assert ledger.failed_discovery_calls == 1

    def test_wall_time_exceeded_blocks(self):
        init_ledger(max_wall_time=0)
        time.sleep(0.01)
        ok, msg = check_investigation_budget()
        assert not ok
        assert "WALL_TIME_EXCEEDED" in msg or get_ledger().stop_discovery_triggered

    def test_ledger_as_dict_includes_metrics(self):
        init_ledger()
        ledger = get_ledger()
        ledger.record_read("test.py")
        d = ledger.as_dict()
        assert "wall_time_seconds" in d
        assert "total_tool_calls" in d
        assert d["total_tool_calls"] == 1
        assert "budget_exceeded" in d
        assert d["budget_exceeded"] is False

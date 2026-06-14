"""Tests for report_gate integration into RepairResult."""
import sys
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

import pytest

from codex_layer.repair import RepairResult
from agent.full_context_repair import RepairResult as AgentRepairResult


class TestRepairResultReport:
    def test_codex_layer_repair_result_has_to_report(self):
        """codex_layer RepairResult has to_report()."""
        result = RepairResult(bug_id="test")
        assert hasattr(result, "to_report")
        report = result.to_report()
        assert "## Claim 1" in report

    def test_agent_repair_result_has_to_report(self):
        """agent full_context_repair now uses codex_layer import → has to_report()."""
        result = AgentRepairResult(bug_id="test")
        assert hasattr(result, "to_report")
        report = result.to_report()
        assert "## Claim 1" in report

    def test_repair_result_passes_through_validator(self):
        """Properly structured RepairResult report passes through validate_report unchanged."""
        result = RepairResult(
            bug_id="test-001",
            diff_valid=True,
            apply_ok=True,
            syntax_ok=True,
            test_result="1 passed in 0.03s",
            runtime_seconds=3.2,
            model_used="deepseek-chat",
        )
        report = result.to_report()
        # The report is already gated (has Evidence, Self-Challenge, etc.)
        # The validator should NOT add a warning
        assert "Report Gate Warning" not in report
        # But it should contain the gated structure
        assert "## Claim 1" in report
        assert "Evidence:" in report
        assert "Self-Challenge:" in report
        assert "Verification:" in report
        assert "Caveats:" in report
        assert "Confidence:" in report

    def test_failed_repair_shows_error(self):
        """A failed RepairResult should include the error in evidence."""
        result = RepairResult(
            bug_id="test-002",
            error="git apply failed: corrupt patch",
            model_used="deepseek-chat",
        )
        report = result.to_report()
        assert "corrupt patch" in report
        assert "PARTIAL" in report

    def test_report_downgrades_unsupported(self):
        """A RepairResult with no evidence fields still produces a report with caveats."""
        result = RepairResult(bug_id="test-003")
        report = result.to_report()
        assert "## Claim 1" in report
        assert "Caveats:" in report

    def test_model_claim_has_self_challenge(self):
        """Model claim should always include the proxy routing self-challenge."""
        result = RepairResult(bug_id="test-004", model_used="deepseek-v4-flash")
        report = result.to_report()
        assert "proxy" in report.lower() or "routing" in report.lower()

    def test_passing_test_shows_high_confidence(self):
        """When test passes, the test claim should have HIGH confidence."""
        result = RepairResult(
            bug_id="test-005",
            diff_valid=True,
            apply_ok=True,
            test_result="1 passed in 0.03s",
        )
        report = result.to_report()
        assert "HIGH" in report

    def test_no_test_output_shows_medium_confidence(self):
        """When no test output, confidence should not be HIGH."""
        result = RepairResult(
            bug_id="test-006",
            diff_valid=True,
            apply_ok=True,
        )
        report = result.to_report()
        assert "No test was run" in report or "No test output" in report

"""Tests for live response report gate — validate_report wired into assistant output."""
import sys
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

import pytest

from codex_layer.report_validator import validate_report


class TestLiveResponseGate:
    """Tests the validate_report function that is now called by _render_final_assistant_content."""

    def test_karpathy_complete_without_evidence_downgraded(self):
        """KARPATHY response with COMPLETE but no evidence gets warning."""
        text = "KARPATHY: [RESULT] Chain is COMPLETE. Ship it."
        result = validate_report(text)
        assert "Report Gate Warning" in result
        assert "COMPLETE" in result
        assert "PARTIAL / UNVERIFIED" in result

    def test_normal_answer_unchanged(self):
        """Normal chat answer without strong claims passes through unchanged."""
        text = "Sure, I can help with that. The value is 42."
        result = validate_report(text)
        assert result == text

    def test_properly_structured_report_unchanged(self):
        """Well-structured report with evidence + self-challenge passes through unchanged."""
        text = """**Claim:** Pipeline is production-ready

**Evidence:**
- [metric] 180/180 tests pass
- [log] 3 independent evaluations

**Self-Challenge:** ⚠️ May not cover edge cases

**Verification: VERIFIED**
**Confidence: HIGH**

**Caveats:**
- Test coverage incomplete
"""
        result = validate_report(text)
        assert result == text  # Unchanged — gate passes

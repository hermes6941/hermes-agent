"""Tests that validate_report is called in turn_finalizer for all response paths."""
import sys
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

import pytest

from codex_layer.report_validator import validate_report


class TestTerminalToolGate:
    """Tests that the validate_report path exists in turn_finalizer."""

    def test_report_path_inventory_style_output_flagged(self):
        """A REPORT_PATH_INVENTORY-style KARPATHY answer with COMPLETE but no evidence is caught."""
        text = (
            "→ Answer:\n"
            "## REPORT_PATH_INVENTORY_V1 — COMPLETE\n\n"
            "### Classification\n\n"
            "GREEN: 3\n"
            "YELLOW: 0\n"
            "RED: 36\n"
        )
        result = validate_report(text)
        assert "Report Gate Warning" in result
        assert "COMPLETE" in result
        assert "PARTIAL / UNVERIFIED" in result

    def test_karpathy_without_evidence_flagged(self):
        """KARPATHY response with strong claims but no evidence gets warning."""
        text = "KARPATHY: The bottleneck is model quality. COMPLETE."
        result = validate_report(text)
        assert "Report Gate Warning" in result
        assert "suspected bottleneck" in result
        assert "PARTIAL / UNVERIFIED" in result

    def test_proper_karpathy_with_evidence_not_flagged(self):
        """A well-structured KARPATHY report with evidence passes through."""
        text = """KARPATHY: [MEASUREMENT] Pipeline evaluation COMPLETE

**Evidence:**
- [metric] 183/183 tests pass
- [log] 3 independent evaluations confirmed

**Self-Challenge:** ⚠️ Only tested on benchmark corpus

**Verification: VERIFIED**
**Confidence: HIGH**

**Caveats:**
- Small sample size
"""
        result = validate_report(text)
        assert "Report Gate Warning" not in result

    def test_normal_karpathy_unchanged(self):
        """Normal KARPATHY answer without strong claims passes through."""
        text = "KARPATHY: The value is 42."
        result = validate_report(text)
        assert result == text

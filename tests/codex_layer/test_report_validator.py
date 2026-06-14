"""Tests for KARPATHY report gate — pre-send response validation."""
import sys
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

import pytest

from codex_layer.report_validator import validate_report, _find_strong_claims


class TestFindStrongClaims:
    def test_finds_complete(self):
        assert _find_strong_claims("Chain is COMPLETE") == ["COMPLETE"]

    def test_finds_production_ready(self):
        assert _find_strong_claims("Pipeline is production-ready") == ["production-ready"]

    def test_finds_bottleneck(self):
        assert _find_strong_claims("Bottleneck is model quality") == ["Bottleneck"]

    def test_finds_highest_roi(self):
        assert _find_strong_claims("highest-ROI fix is filtering") == ["highest-ROI"]

    def test_finds_go_nogo(self):
        assert _find_strong_claims("GO / NO-GO: GO") == ["GO / NO-GO"]

    def test_no_claims_returns_empty(self):
        assert _find_strong_claims("The sky is blue.") == []


class TestValidateReport:
    def test_gated_production_ready_passes(self):
        """A properly structured report with evidence + self-challenge passes."""
        text = """**Claim:** Pipeline is production-ready

**Evidence:**
- [metric] 158/158 tests pass
- [log] 3 independent evaluations

**Self-Challenge:** ⚠️ May not cover all edge cases

**Verification: VERIFIED**
**Confidence: HIGH**

**Caveats:**
- Test coverage may be incomplete
"""
        result = validate_report(text)
        assert result == text  # Unchanged — gate passes

    def test_ungated_complete_gets_downgraded(self):
        """'COMPLETE' without evidence gets downgrade warning prepended."""
        text = "Chain is COMPLETE. Everything works."
        result = validate_report(text)
        assert result != text  # Modified
        assert "Report Gate Warning" in result
        assert "COMPLETE" in result
        assert "PARTIAL / UNVERIFIED" in result

    def test_ungated_production_ready_gets_downgraded(self):
        """'production-ready' without evidence gets downgraded."""
        text = "Pipeline is production-ready. Ship it."
        result = validate_report(text)
        assert "Report Gate Warning" in result
        assert "production candidate" in result

    def test_ungated_bottleneck_gets_downgraded(self):
        """'bottleneck' without self-challenge gets downgraded."""
        text = "The bottleneck is model quality."
        result = validate_report(text)
        assert "Report Gate Warning" in result
        assert "suspected bottleneck" in result

    def test_ungated_highest_roi_gets_downgraded(self):
        """'highest-ROI' without evidence gets downgraded."""
        text = "highest-ROI fix is filtering support files."
        result = validate_report(text)
        assert "Report Gate Warning" in result
        assert "likely highest-ROI" in result

    def test_no_strong_claims_passes(self):
        """A report with no strong claims is not flagged."""
        text = "The fix rate improved from 0% to 88%. Three bugs remain."
        result = validate_report(text)
        assert result == text  # Unchanged

    def test_empty_text_passes(self):
        """Empty text is not flagged."""
        assert validate_report("") == ""

    def test_report_with_table_passes(self):
        """A report with a markdown table counts as evidence but still needs other sections."""
        text = """COMPLETE

| Metric | Value |
|--------|-------|
| Tests  | 158   |
"""
        result = validate_report(text)
        # Table is evidence but other sections missing
        assert "Report Gate Warning" in result
        assert "Evidence" not in result.split("Report Gate Warning")[1].split("Missing sections")[0] if "Missing sections" in result else True
        # Missing sections should list Self-Challenge, Verification, etc.
        assert "Self-Challenge" in result

    def test_success_claim_without_evidence_downgraded(self):
        """'success' claim without evidence pattern gets flagged."""
        text = "The repair was a success. All tests pass."
        result = validate_report(text)
        assert "Report Gate Warning" in result

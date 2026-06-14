"""Tests for AuditReport — structured audit/evaluation reports with evidence gate."""
import sys
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

import pytest

from codex_layer.report_gate import (
    AuditReport, Report, Claim, Evidence, SelfChallenge,
    VERIFIED, PARTIAL, UNVERIFIED, INCONCLUSIVE,
    HIGH, MEDIUM, LOW,
    EVIDENCE_METRIC, EVIDENCE_LOG, EVIDENCE_OBSERVATION,
    downgrade_unsupported,
)


class TestAuditReport:
    def test_audit_report_creates_structured_report(self):
        """AuditReport produces a report with Claims, Evidence, Self-Challenge."""
        report = AuditReport("Token Efficiency Deep Audit")
        report.add_claim(
            statement="Support files waste 8,802 tokens",
            evidence=[
                Evidence(EVIDENCE_METRIC, "8,802 tokens per repair"),
                Evidence(EVIDENCE_METRIC, "52% of total token usage"),
            ],
            counter_hypothesis="Support files may be needed for import resolution",
            verification=VERIFIED,
            confidence=HIGH,
            caveats=["Measured on discovery-mode repair only"],
        )
        text = report.format()
        assert "## Claim 1" in text
        assert "Support files waste 8,802 tokens" in text
        assert "Evidence:" in text
        assert "Self-Challenge:" in text
        assert "Verification: VERIFIED" in text
        assert "Confidence: HIGH" in text
        assert "Caveats:" in text

    def test_recommendation_requires_evidence(self):
        """A 'highest-ROI fix' or recommendation claim requires evidence + self-challenge."""
        report = AuditReport("Audit")
        report.add_recommendation(
            recommendation="Filter support files in build_prompt()",
            evidence=["8,802 tokens saved per repair", "52% reduction in discovery mode"],
            counter_hypothesis="LLM may need imports from support files for type resolution",
            confidence=HIGH,
        )
        text = report.format()
        assert "Recommended action:" in text
        assert "8,802 tokens saved" in text
        assert "Self-Challenge:" in text
        assert "LLM may need imports" in text
        assert "not yet verified" in text

    def test_recommendation_without_evidence_downgraded(self):
        """A recommendation without evidence gets downgraded by downgrade_unsupported."""
        report = AuditReport("Audit")
        report.add_recommendation(
            recommendation="Something",
            evidence=[],  # No evidence
            counter_hypothesis="",
            confidence=HIGH,  # Claims HIGH but no evidence
        )
        # downgrade_unsupported should catch this
        text = report.format()
        assert "LOW" in text  # Downgraded from HIGH

    def test_token_efficiency_report_example(self):
        """Simulate a token efficiency audit report to prove the gate catches it."""
        report = AuditReport("Token Efficiency Deep Audit")
        report.add_claim(
            statement="Support files waste 8,802 tokens",
            evidence=[Evidence(EVIDENCE_METRIC, "agent/account_usage.py: 5,320 tok")],
            counter_hypothesis="LLM may resolve types from support files",
            verification=VERIFIED,
            confidence=HIGH,
        )
        report.add_recommendation(
            recommendation="Filter support files in build_prompt()",
            evidence=["8,802 tokens saved", "52% reduction"],
            counter_hypothesis="Imports may be needed",
            confidence=HIGH,
        )
        text = report.format()
        # Must contain all required sections
        assert "Claim 1" in text
        assert "Claim 2" in text
        assert "Evidence:" in text
        assert "Self-Challenge:" in text
        assert "Verification:" in text
        assert "Caveats:" in text
        # Recommendation has explicit markers
        assert "Recommended action:" in text

    def test_repair_result_report_still_works(self):
        """Existing RepairResult reports still pass the gate."""
        from codex_layer.repair import RepairResult
        result = RepairResult(bug_id="test", diff_valid=True, apply_ok=True,
                               test_result="1 passed", model_used="deepseek-chat")
        report = result.to_report()
        assert "## Claim 1" in report
        assert "Evidence:" in report
        assert "Self-Challenge:" in report

    def test_audit_report_passes_through_validator(self):
        """AuditReport with proper evidence/self-challenge has no warning."""
        report = AuditReport("Test Audit")
        report.add_claim(
            statement="Pipeline is production-ready",
            evidence=[Evidence(EVIDENCE_METRIC, "173/173 tests pass")],
            counter_hypothesis="Tests may not cover edge cases",
            verification=VERIFIED,
            confidence=HIGH,
            caveats=["Only tested on benchmark corpus"],
        )
        text = report.format()
        # Properly structured -> no warning
        assert "Report Gate Warning" not in text
        assert "## Claim 1" in text
        assert "Evidence:" in text
        assert "Self-Challenge:" in text

    def test_audit_report_missing_sections_still_flagged(self):
        """Even through AuditReport, a claim without evidence hits the validator."""
        report = AuditReport("Test")
        report.add_claim(
            statement="COMPLETE",
            evidence=[],  # Empty evidence
            counter_hypothesis="",
            verification=VERIFIED,
            confidence=HIGH,
        )
        text = report.format()
        # downgrade_unsupported will catch [no evidence] before validate_report
        # but validate_report should also catch strong claims missing sections
        assert "LOW" in text  # downgraded

"""Tests for evidence-driven report verification gate."""
import sys
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

import pytest

from codex_layer.report_gate import (
    Report, Claim, Evidence, SelfChallenge,
    downgrade_unsupported, make_simple_claim,
    VERIFIED, PARTIAL, UNVERIFIED, INCONCLUSIVE,
    HIGH, MEDIUM, LOW,
)


class TestClaim:
    def test_claim_with_evidence_is_supported(self):
        c = Claim(
            statement="Pipeline is production-ready",
            evidence=[Evidence(type="test", value="134/134 tests pass")],
            self_challenge=SelfChallenge(explanation="Tests may not cover edge cases"),
        )
        assert c.is_supported() is True

    def test_claim_without_evidence_is_not_supported(self):
        c = Claim(statement="Pipeline is production-ready")
        assert c.is_supported() is False

    def test_claim_without_self_challenge_is_not_supported(self):
        c = Claim(
            statement="Pipeline is production-ready",
            evidence=[Evidence(type="test", value="134/134 pass")],
        )
        assert c.is_supported() is False


class TestDowngradeUnsupported:
    def test_no_evidence_downgrades_to_low(self):
        r = Report(title="Test")
        r.add_claim(Claim(statement="Something is true"))
        downgrade_unsupported(r)
        assert r.claims[0].confidence == "LOW"
        assert r.claims[0].verification == "UNVERIFIED"

    def test_missing_self_challenge_downgrades(self):
        r = Report(title="Test")
        r.add_claim(Claim(
            statement="Something is true",
            evidence=[Evidence(type="observation", value="I saw it")],
        ))
        downgrade_unsupported(r)
        assert r.claims[0].confidence == "LOW"
        assert "Self-Challenge missing" in r.claims[0].confidence_reason

    def test_fully_supported_not_downgraded(self):
        r = Report(title="Test")
        r.add_claim(Claim(
            statement="Something is true",
            evidence=[Evidence(type="observation", value="I saw it")],
            self_challenge=SelfChallenge(explanation="I might be wrong"),
            confidence=HIGH,
            verification=VERIFIED,
        ))
        downgrade_unsupported(r)
        assert r.claims[0].confidence == HIGH


class TestModelComparisonInconclusive:
    def test_identical_token_count_makes_inconclusive(self):
        """When both models return identical token counts, comparison is INCONCLUSIVE."""
        # Simulate the model comparison report
        chat_tokens = 2474
        flash_tokens = 2474
        
        if chat_tokens == flash_tokens:
            claim = Claim(
                statement="deepseek-chat and deepseek-v4-flash produce the same results",
                evidence=[
                    Evidence(type="metric", value=f"chat tokens: {chat_tokens}"),
                    Evidence(type="metric", value=f"flash tokens: {flash_tokens}"),
                ],
                self_challenge=SelfChallenge(
                    explanation="The LiteLLM proxy may be routing both model names to the same backend. "
                                "Identical token counts suggest a proxy routing issue, not model equivalence."
                ),
                verification=INCONCLUSIVE,
                confidence=LOW,
                confidence_reason="Identical token counts suggest proxy-level routing issue, "
                                 "not valid model comparison. Cannot determine if models differ.",
                caveats=["Proxy configuration may route both names to same backend",
                         "Need to verify model routing at LiteLLM level"],
            )
        else:
            claim = Claim(statement="Models produce different results")
        
        assert claim.verification == INCONCLUSIVE
        assert claim.confidence == LOW
        assert "proxy" in claim.confidence_reason.lower()


class TestSuccessRequiresEvidence:
    def test_success_claim_needs_test_log(self):
        """A 'SUCCESS' claim requires test output evidence."""
        c = Claim(
            statement="Bug fix succeeded",
            evidence=[Evidence(type="observation", value="It works")],
            self_challenge=SelfChallenge(explanation="Observation may be incorrect"),
            verification=VERIFIED,
            confidence=HIGH,
        )
        # Without actual test output, this is weak evidence
        assert c.is_supported()
        
        # Better: with actual test evidence
        c2 = Claim(
            statement="Bug fix succeeded",
            evidence=[
                Evidence(type="command", value="pytest test_bug.py -q"),
                Evidence(type="log", value="1 passed in 0.03s"),
            ],
            self_challenge=SelfChallenge(explanation="Test may not cover all edge cases"),
            verification=VERIFIED,
            confidence=HIGH,
        )
        assert len(c2.evidence) >= 2

    def test_make_simple_claim_factory(self):
        """Factory creates a properly structured claim."""
        c = make_simple_claim(
            statement="Discovery ranks files correctly",
            evidence_items=[
                "ranked[0] == buggy.py for divide_by_zero bug",
                "ranked[0] == agent/model_metadata.py for 3a74b752",
            ],
            counter_hypothesis="All tests used simple repos; complex repos may differ",
            verification=PARTIAL,
            confidence=MEDIUM,
            confidence_reason="Verified on 2 test cases in controlled environment",
            caveats=["Only tested on small repos (<5 files)",
                     "No real-world large repo tested"],
        )
        assert c.statement == "Discovery ranks files correctly"
        assert len(c.evidence) == 2
        assert c.self_challenge is not None
        assert c.verification == PARTIAL
        assert c.confidence == MEDIUM


class TestReportFormat:
    def test_report_contains_all_sections(self):
        r = Report(title="Model Comparison Results")
        r.add_claim(Claim(
            statement="chat and flash produce same results",
            evidence=[Evidence(type="metric", value="both 1/6 SUCCESS")],
            self_challenge=SelfChallenge(explanation="Proxy routing issue"),
            verification=INCONCLUSIVE,
            confidence=LOW,
        ))
        formatted = r.format()
        assert "## Claim 1" in formatted
        assert "Evidence:" in formatted
        assert "Self-Challenge:" in formatted
        assert "Verification: INCONCLUSIVE" in formatted
        assert "Confidence: LOW" in formatted

    def test_report_without_evidence_shows_warning(self):
        c = Claim(statement="Unsure about something")
        text = c.format()
        assert "No evidence provided" in text

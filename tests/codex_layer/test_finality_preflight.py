"""Tests for FINALITY_REPORT_PREFLIGHT_V1."""
import pytest

from codex_layer.finality_preflight import (
    check_finality_preflight,
    has_finality_claims,
    has_malformed_markup,
    has_required_sections,
)


class TestHasFinalityClaims:
    def test_verified_detected(self):
        assert has_finality_claims("Result: VERIFIED")

    def test_complete_detected(self):
        assert has_finality_claims("Investigation is complete.")

    def test_stable_detected(self):
        assert has_finality_claims("System is stable.")

    def test_pass_count_detected(self):
        assert has_finality_claims("15/15 pass")

    def test_plain_text_not_detected(self):
        assert not has_finality_claims("What is the weather today?")

    def test_empty_not_detected(self):
        assert not has_finality_claims("")


class TestHasMalformedMarkup:
    def test_close_parameter_detected(self):
        assert has_malformed_markup("text </parameter>")

    def test_close_invoke_detected(self):
        assert has_malformed_markup("text </invoke>")

    def test_dsml_detected(self):
        assert has_malformed_markup("DSML")

    def test_invoke_open_detected(self):
        assert has_malformed_markup('<invoke name="foo"')

    def test_clean_text_not_detected(self):
        assert not has_malformed_markup("Clean report text.")

    def test_empty_not_detected(self):
        assert not has_malformed_markup("")


class TestHasRequiredSections:
    FULL_REPORT = """
**Evidence:** 15/15 pass
**Self-Challenge:** Single bug set
**Verification: VERIFIED**
**Caveats:** 3 bugs only
**Confidence: HIGH**

UNKNOWN_REGISTRY:
Nothing unknown.

ASSUMPTION_REGISTRY:
All verified.

BYPASS_REGISTRY:
None.

ALTERNATIVE_ARCHITECTURES:
All covered.

CHEAPEST_NEXT_EXPERIMENT:
Done.

EXPECTED_INFORMATION_GAIN:
HIGH.

CONFIDENCE_LEVEL:
HIGH
"""

    def test_full_report_passes(self):
        passes, missing = has_required_sections(self.FULL_REPORT)
        assert passes, f"Missing: {missing}"

    def test_missing_evidence_fails(self):
        passes, missing = has_required_sections("**Self-Challenge:** x")
        assert not passes
        assert any("Evidence" in m for m in missing)

    def test_missing_registries_fails(self):
        """Missing registries fails when report gate is also missing."""
        passes, missing = has_required_sections(
            "**Evidence:** x\n"
        )
        assert not passes, "Should fail — missing both report gate and registries"

    def test_missing_registries_with_full_report_gate_passes(self):
        """When report gate is complete, governor sections are optional."""
        passes, missing = has_required_sections(
            "**Evidence:** x\n"
            "**Self-Challenge:** x\n"
            "**Verification: VERIFIED**\n"
            "**Caveats:** x\n"
            "**Confidence: HIGH**\n"
        )
        assert passes, f"Should pass — report gate complete even without registries: {missing}"


class TestCheckFinalityPreflight:
    FULL_REPORT = (
        "**Evidence:** 15/15 pass\n"
        "**Self-Challenge:** Single bug set\n"
        "**Verification: VERIFIED**\n"
        "**Caveats:** 3 bugs only\n"
        "**Confidence: HIGH**\n"
        "UNKNOWN_REGISTRY: none\n"
        "ASSUMPTION_REGISTRY: all verified\n"
        "BYPASS_REGISTRY: none\n"
        "ALTERNATIVE_ARCHITECTURES: covered\n"
        "CHEAPEST_NEXT_EXPERIMENT: done\n"
        "EXPECTED_INFORMATION_GAIN: high\n"
        "CONFIDENCE_LEVEL: high\n"
    )

    def test_complete_report_passes(self):
        ok, reason = check_finality_preflight(self.FULL_REPORT)
        assert ok, f"Should pass: {reason}"

    def test_malformed_markup_rejected(self):
        ok, reason = check_finality_preflight("COMPLETE. </parameter>")
        assert not ok
        assert "MALFORMED" in reason

    def test_finality_without_sections_rejected(self):
        ok, reason = check_finality_preflight("The system is COMPLETE and VERIFIED.")
        assert not ok
        assert "FINALITY_PREFLIGHT_BLOCKED" in reason
        assert "missing" in reason

    def test_no_finality_no_sections_passes(self):
        """Reports without finality claims pass even without sections."""
        ok, reason = check_finality_preflight("What is the weather?")
        assert ok

    def test_15_of_15_requires_sections(self):
        """'15/15 pass' triggers finality detection."""
        ok, reason = check_finality_preflight("15/15 pass across all runs.")
        assert not ok
        assert "FINALITY_PREFLIGHT_BLOCKED" in reason

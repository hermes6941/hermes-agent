"""Tests for live response report gate — validate_report wired into assistant output."""
import sys
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

import pytest

from codex_layer.report_validator import (
    enforce_response_format,
    format_response_for_delivery,
    validate_report,
)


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


_FULLY_COMPLIANT = """\
KARPATHY: [ANSWER] The value is 2.

→ Answer:
2

→ Pro Verdict:
**Evidence:** Direct computation.
**Self-Challenge:** Trivial query — no alternative.
**Verification: VERIFIED**
**Confidence: HIGH**
**Caveats:** None.

→ Action Needed:
None."""


class TestEnforceResponseFormat:
    """Tests for enforce_response_format — universal KARPATHY/Pro Verdict wrapper."""

    def test_bare_answer_2_wrapped(self):
        """Regression: bare '2' gets wrapped with KARPATHY header and Pro Verdict."""
        text = "2"
        result = enforce_response_format(text)
        assert result.startswith("KARPATHY: ")
        assert "→ Answer:" in result
        assert "→ Pro Verdict:" in result
        assert "2" in result
        # Original bare text is preserved inside the structure
        assert "2" in result.split("→ Answer:")[1].split("→ Pro Verdict:")[0]

    def test_bare_one_plus_one_wrapped(self):
        """Regression: '1+1=?' bare response gets structured."""
        text = "1+1=2"
        result = enforce_response_format(text)
        assert result.startswith("KARPATHY: ")
        assert "→ Answer:" in result
        assert "→ Pro Verdict:" in result
        assert "1+1=2" in result

    def test_fully_compliant_passthrough(self):
        """Fully compliant response with ALL required sections passes through."""
        result = enforce_response_format(_FULLY_COMPLIANT)
        assert result == _FULLY_COMPLIANT

    def test_partial_karpathy_header_no_sections_wrapped(self):
        """KARPATHY header alone (missing all Pro Verdict sections) gets wrapped."""
        text = "KARPATHY: [ANSWER] The value is 2."
        result = enforce_response_format(text)
        assert result != text  # Wrapped because sections missing
        assert "→ Answer:" in result
        assert "→ Pro Verdict:" in result
        assert "2" in result
        assert "**Evidence:**" in result
        assert "**Self-Challenge:**" in result
        assert "**Verification: VERIFIED**" in result
        assert "**Confidence: HIGH**" in result
        assert "**Caveats:**" in result
        assert "→ Action Needed:" in result

    def test_existing_full_structure_passthrough(self):
        """Full Pro Verdict structure with ALL sections passes through unchanged."""
        text = """KARPATHY: [MEASUREMENT] Pipeline evaluation COMPLETE

→ Answer:
COMPLETE

→ Pro Verdict:
**Evidence:**
- [metric] 183/183 tests pass

**Self-Challenge:** ⚠️ Only tested on benchmark corpus

**Verification: VERIFIED**
**Confidence: HIGH**

**Caveats:**
- Small sample size

→ Action Needed:
None."""
        result = enforce_response_format(text)
        assert result == text

    def test_empty_text_unchanged(self):
        """Empty text is not wrapped."""
        assert enforce_response_format("") == ""

    def test_whitespace_only_unchanged(self):
        """Whitespace-only text is not wrapped."""
        assert enforce_response_format("   \n  ") == "   \n  "

    def test_proper_sections_preserved_after_validate_report(self):
        """Chained: enforce_response_format + validate_report on bare '2'.
        The wrapped response should pass validate_report unchanged (no strong claims)."""
        text = "2"
        wrapped = enforce_response_format(text)
        # validate_report should not modify the wrapped response
        validated = validate_report(wrapped)
        assert validated == wrapped

    def test_partial_structure_answer_extracted(self):
        """Partial LLM output with → Answer but no Pro Verdict sections gets wrapped."""
        text = "→ Answer:\n2\n\n→ Pro Verdict:\nTrivial."
        result = enforce_response_format(text)
        assert result.startswith("KARPATHY: ")
        assert "→ Answer:" in result
        assert "**Evidence:**" in result
        assert "**Self-Challenge:**" in result

    def test_audit_style_report_wrapped(self):
        """A report-style heading (## AUDIT) without KARPATHY gets wrapped."""
        text = "## ACTIVE_RESPONSE_SURFACE_AUDIT_V1\n\n### Surface inventory\n..."
        result = enforce_response_format(text)
        assert result.startswith("KARPATHY: [LIVE_RESPONSE]")
        assert "→ Answer:" in result
        assert "**Evidence:**" in result


class TestResponseGovernanceCoverage:
    """Tests that the two highest-risk CLI bypasses are closed.

    Path 1: CLI -q mode (hermes -q "1+1=?") — previously bare print(response).
    Path 2: CLI streaming interactive — previously skip formatting via pass.

    Both now route through _format_for_delivery which calls
    enforce_response_format() + validate_report().
    """

    def test_q_mode_bare_answer_gets_wrapped(self):
        """CLI -q path: bare '2' is wrapped by the governance chain.

        This simulates what _format_for_delivery('2') would do, which is
        what the -q path now calls before print().
        """
        text = "2"
        formatted = enforce_response_format(text)
        validated = validate_report(formatted)
        # The chain must produce KARPATHY + Answer + Pro Verdict
        assert validated.startswith("KARPATHY: ")
        assert "→ Answer:" in validated
        assert "→ Pro Verdict:" in validated
        assert "2" in validated

    def test_q_mode_formatted_passthrough(self):
        """CLI -q path: fully compliant response passes through."""
        formatted = enforce_response_format(_FULLY_COMPLIANT)
        validated = validate_report(formatted)
        assert validated == _FULLY_COMPLIANT  # Unchanged

    def test_streaming_post_flush_bare_wrapped(self):
        """CLI streaming path: bare response triggers re-format display.

        This simulates the _format_for_delivery(response) check that runs
        after streaming completes. If the response is bare, it gets wrapped.
        """
        text = "1+1=2"
        formatted = enforce_response_format(text)
        # The formatted version differs from original — this is the signal
        # that triggers the re-display Panel in the streaming path.
        assert formatted != text
        assert formatted.startswith("KARPATHY: ")

    def test_streaming_post_flush_formatted_passthrough(self):
        """CLI streaming path: fully compliant response passes post-flush check."""
        formatted = enforce_response_format(_FULLY_COMPLIANT)
        # Formatted == original means the streaming path's `if _formatted != response`
        # check evaluates False — no re-Panel needed.
        assert formatted == _FULLY_COMPLIANT

    def test_q_mode_empty_response_unchanged(self):
        """CLI -q path: empty response is not transformed."""
        text = ""
        assert enforce_response_format(text) == ""
        assert validate_report(text) == ""

    def test_governance_chain_preserves_answer_value(self):
        """The governance chain preserves the original answer in → Answer section."""
        text = "Paris"
        formatted = enforce_response_format(text)
        # Answer value preserved
        assert "Paris" in formatted
        # Answer section contains the original value
        answer_part = formatted.split("→ Answer:")[1].split("→ Pro Verdict:")[0]
        assert "Paris" in answer_part


class TestReportGateDedup:
    """Tests that validate_report does not produce duplicate warnings."""

    def test_invalid_report_one_warning(self):
        """A report with strong claims but no evidence gets exactly one warning."""
        text = "COMPLETE. Everything works. No evidence provided."
        result = validate_report(text)
        assert "⚠️ **Report Gate Warning**" in result
        # Only one warning block
        assert result.count("⚠️ **Report Gate Warning**") == 1

    def test_valid_report_zero_warnings(self):
        """A fully compliant report gets zero warnings."""
        text = """KARPATHY: [TEST] Done

→ Answer:
Done

→ Pro Verdict:
**Evidence:** Test evidence.
**Self-Challenge:** None needed.
**Verification: VERIFIED**
**Confidence: HIGH**
**Caveats:** None.

→ Action Needed:
None."""
        result = validate_report(text)
        assert "⚠️ **Report Gate Warning**" not in result
        assert result == text

    def test_double_validate_no_duplicate(self):
        """Calling validate_report twice on the same text produces one warning."""
        text = "COMPLETE. Everything works. No evidence."
        first = validate_report(text)
        assert first.count("⚠️ **Report Gate Warning**") == 1
        second = validate_report(first)
        assert second.count("⚠️ **Report Gate Warning**") == 1
        assert second == first  # Exactly the same output

    def test_format_for_delivery_then_validate_no_duplicate(self):
        """format_response_for_delivery + validate_report on same text = one warning."""
        text = "COMPLETE."
        governed = format_response_for_delivery(text)
        # governed text has all required sections (enforce_response_format wrapped it)
        # So validate_report shouldn't add a warning
        result = validate_report(governed)
        assert "⚠️ **Report Gate Warning**" not in result
        assert result == governed


class TestFormatResponseForDelivery:
    """Tests for format_response_for_delivery — the shared governance wrapper."""

    def test_oneshot_bare_2_formatted(self):
        """Simulates oneshot -z path: bare '2' gets wrapped."""
        result = format_response_for_delivery("2")
        assert result.startswith("KARPATHY: ")
        assert "→ Answer:" in result
        assert "→ Pro Verdict:" in result
        assert "2" in result

    def test_oneshot_karpathy_passthrough(self):
        """Oneshot -z path: fully compliant response passes through."""
        result = format_response_for_delivery(_FULLY_COMPLIANT)
        assert result == _FULLY_COMPLIANT

    def test_oneshot_strong_claim_wrapped_then_not_downgraded(self):
        """Oneshot -z path: strong claims in bare text get wrapped first,
        then the wrapped version has all sections so validate_report passes."""
        text = "COMPLETE. Everything works."
        result = format_response_for_delivery(text)
        # enforce_response_format wraps bare text with full structure
        assert result.startswith("KARPATHY: ")
        assert "→ Answer:" in result
        assert "→ Pro Verdict:" in result
        # validate_report sees the wrapped version with sections → no warning
        assert "Report Gate Warning" not in result

    def test_oneshot_empty_unchanged(self):
        """Oneshot -z path: empty response unchanged."""
        assert format_response_for_delivery("") == ""

    def test_shared_identity_with_cli_path(self):
        """format_response_for_delivery produces same result as cli._format_for_delivery."""
        # This test validates the shared function contract.
        # Both cli._format_for_delivery and oneshot.py use this same function.
        result = format_response_for_delivery("test")
        assert result != "test"  # bare text gets wrapped
        assert "KARPATHY:" in result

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
**Evidence:** Direct math.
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
        assert "**Verification: UNVERIFIED**" in result
        assert "**Confidence: LOW**" in result
        assert "**Caveats:**" in result
        assert "→ Action Needed:" in result
        assert "Resend with canonical" in result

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
        assert result.startswith("KARPATHY: [FALLBACK_FORMAT]")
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


class TestLiveResponseRoutingBypass:
    """Tests that engineering/verification responses are NOT routed to LIVE_RESPONSE.

    LIVE_RESPONSE is the canned fallback from _build_full_contract() that produces:
      KARPATHY: [LIVE_RESPONSE] {answer}
      Evidence: Direct computation.

    Engineering verification responses must NOT be replaced by this fallback.
    """

    def _kv(self, text: str) -> str:
        """Returns the KARPATHY header value area, or ''."""
        import re
        m = re.search(r"^KARPATHY:\s*\[([^\]]*)\]", text)
        return m.group(1) if m else ""

    # ── Test 1: Trivial query may use LIVE_RESPONSE ──

    def test_trivial_math_may_use_live_response(self):
        """'what is 2+2?' is trivial — FALLBACK_FORMAT is acceptable."""
        text = "4"
        result = format_response_for_delivery(text)
        # Bare answer gets wrapped — FALLBACK for trivial queries
        assert result.startswith("KARPATHY: ")
        assert "4" in result

    # ── Test 2: Engineering benchmark must NOT use LIVE_RESPONSE ──

    def test_engineering_benchmark_avoids_live_response(self):
        """A fully-formatted engineering report with all sections passes through."""
        text = """KARPATHY: [REAL_BUG_BATCH] [3 bugs run] [not redundant] [no simpler way]

→ Answer:
REAL_BUG_BATCH_GENERALIZATION_WEAK

→ Pro Verdict:

**Evidence — Batch results:**

| Metric | B1 | B2 | B3 |
|--------|----|----|----|
| diff_valid | True | True | True |
| apply_ok | True | True | True |
| syntax_ok | True | False | True |
| verify_ok | VERIFIED_SAFE | TEST_FAILED | SYNTAX_REJECTED |
| test_result | 2p/0f | 0p/3f | 0p/0f |

**Self-Challenge:** Results may vary with different LLM temperature.

**Verification: VERIFIED**
**Caveats:** Single run, not averaged.
**Confidence: HIGH**

→ Action Needed:
None."""
        result = format_response_for_delivery(text)
        # Must NOT be replaced by LIVE_RESPONSE
        assert "LIVE_RESPONSE" not in result, \
            f"Engineering report was replaced by LIVE_RESPONSE. Got:\n{result[:200]}"
        # Original evidence must be preserved
        assert "**Evidence —" in result or "**Evidence:**" in result

    # ── Test 3: Verification prompt must NOT use LIVE_RESPONSE ──

    def test_verification_report_avoids_live_response(self):
        """A verification report with apply_ok/syntax_ok sections passes through."""
        text = """KARPATHY: [VERIFY_PATCH] [import resolved] [not redundant]

→ Answer:
VERIFY_PATCH_IMPORT_GAP_FIXED

→ Pro Verdict:

**Evidence:**

| Gate | Value |
|------|-------|
| import path | resolved |
| apply_ok | True |
| syntax_ok | True |
| verify_ok | VERIFIED_SAFE |

**Self-Challenge:** Single run.

**Verification: VERIFIED**
**Caveats:** None identified.
**Confidence: HIGH**

→ Action Needed:
None."""
        result = format_response_for_delivery(text)
        assert "LIVE_RESPONSE" not in result, \
            f"Verification report replaced by LIVE_RESPONSE. Got:\n{result[:200]}"
        assert "apply_ok" in result
        assert "syntax_ok" in result
        assert "verify_ok" in result

    # ── Test 4: Non-standard evidence heading passes through ──

    def test_evidence_dash_heading_passes_through(self):
        """**Evidence — text:** style heading is accepted."""
        text = """KARPATHY: [TEST] [dash evidence] [not redundant]

→ Answer:
TEST_PASSED

→ Pro Verdict:

**Evidence — Investigation results:**

| Metric | Value |
|--------|-------|
| diff_valid | True |

**Self-Challenge:** None.

**Verification: VERIFIED**
**Caveats:** None.
**Confidence: HIGH**

→ Action Needed:
None."""
        result = format_response_for_delivery(text)
        assert "LIVE_RESPONSE" not in result
        assert "**Evidence —" in result or "**Evidence:**" in result


class TestEngineeringLiveResponseGuard:
    """Tests that engineering responses cannot enter LIVE_RESPONSE fallback."""

    def test_engineering_bare_blocked_not_live(self):
        """Bare engineering text gets autowrapped with evidence sections, not LIVE_RESPONSE."""
        text = "KARPATHY: [VERIFY_PATCH] import resolved. apply_ok=True syntax_ok=True verify_ok=VERIFIED_SAFE"
        result = format_response_for_delivery(text)
        # LIVE_RESPONSE must NOT appear
        assert not result.startswith("KARPATHY: [LIVE_RESPONSE]"), \
            f"Response starts with LIVE_RESPONSE: {result[:80]}"
        # ENGINEERING_RESPONSE_BLOCKED should not appear — autowrap resolves it
        assert "ENGINEERING_RESPONSE_BLOCKED" not in result, \
            f"Response should be autowrapped, not blocked. Got:\n{result[:200]}"
        # Evidence must be extracted from the text
        assert "**Evidence:**" in result
        assert "apply_ok: True" in result
        assert "syntax_ok: True" in result
        assert "verify_ok: VERIFIED_SAFE" in result
        # Verification default
        assert "Verification: UNVERIFIED" in result
        assert "Confidence: LOW" in result

    def test_benchmark_bare_blocked_not_live(self):
        """Benchmark text gets autowrapped, not LIVE_RESPONSE."""
        text = "KARPATHY: [BENCH] real_bug results: diff_valid=True apply_ok=True verify_ok=VERIFIED_SAFE"
        result = format_response_for_delivery(text)
        assert not result.startswith("KARPATHY: [LIVE_RESPONSE]"), \
            f"Response starts with LIVE_RESPONSE: {result[:80]}"
        assert "ENGINEERING_RESPONSE_BLOCKED" not in result, \
            f"Response should be autowrapped, not blocked. Got:\n{result[:200]}"
        # Evidence extracted
        assert "**Evidence:**" in result
        assert "diff_valid: True" in result
        assert "verify_ok: VERIFIED_SAFE" in result

    def test_evidence_colon_passes(self):
        """Engineering response with **Evidence:** heading passes through."""
        text = """KARPATHY: [TEST] [col evidence] [not redundant]

→ Answer:
TEST_PASSED

→ Pro Verdict:

**Evidence:**
| Gate | Value |
|------|-------|
| apply_ok | True |

**Self-Challenge:** None.
**Verification: VERIFIED**
**Caveats:** None.
**Confidence: HIGH**

→ Action Needed:
None."""
        result = format_response_for_delivery(text)
        assert "LIVE_RESPONSE" not in result
        assert "ENGINEERING_RESPONSE_BLOCKED" not in result
        assert "**Evidence:**" in result
        assert result == text  # Pass through unchanged

    def test_evidence_dash_normalizes(self):
        """Engineering response with **Evidence —** heading passes through or normalizes."""
        text = """KARPATHY: [TEST] [dash evidence] [not redundant]

→ Answer:
TEST_PASSED

→ Pro Verdict:

**Evidence — Investigation:**

| Metric | Value |
|--------|-------|
| apply_ok | True |

**Self-Challenge:** None.
**Verification: VERIFIED**
**Caveats:** None.
**Confidence: HIGH**

→ Action Needed:
None."""
        result = format_response_for_delivery(text)
        assert "LIVE_RESPONSE" not in result
        assert "ENGINEERING_RESPONSE_BLOCKED" not in result
        # Must preserve the dash evidence heading
        assert "**Evidence —" in result

    def test_missing_evidence_autowrapped(self):
        """Engineering response without Evidence section gets autowrapped, not blocked."""
        text = """KARPATHY: [MINI_CODEX] [3 bugs run] apply_ok=True syntax_ok=True verify_ok=TEST_FAILED

Results: 2/3 fixed. Failure in 9ca969734."""
        result = format_response_for_delivery(text)
        assert "LIVE_RESPONSE" not in result
        assert "ENGINEERING_RESPONSE_BLOCKED" not in result
        # Autowrapped evidence sections present
        assert "**Evidence:**" in result
        assert "apply_ok: True" in result
        assert "syntax_ok: True" in result
        assert "verify_ok: TEST_FAILED" in result
        # Defaults
        assert "Verification: UNVERIFIED" in result
        assert "Confidence: LOW" in result

    def test_live_response_engineering_blocked(self):
        """LIVE_RESPONSE remains blocked — engineering markers trigger autowrap."""
        text = "COMPLETE. Everything works. benchmark results ready."
        result = format_response_for_delivery(text)
        # Must NOT produce LIVE_RESPONSE header
        assert not result.startswith("KARPATHY: [LIVE_RESPONSE]"), \
            f"LIVE_RESPONSE appeared: {result[:80]}"
        # Autowrap adds evidence sections
        assert "**Evidence:**" in result or "Evidence:" in result
        assert "Verification: UNVERIFIED" in result or "Verification:" in result

    def test_non_engineering_unchanged(self):
        """Non-engineering chat is not forced into report format."""
        text = "The value is 42. That's my final answer."
        result = format_response_for_delivery(text)
        # Not engineering — may get FALLBACK_FORMAT wrapper but NOT forced into report
        assert "Evidence:" in result or "→ Answer:" in result
        assert "42" in result

    def test_trivial_math_no_engineering_markers(self):
        """Trivial '2+2=4' may get FALLBACK_FORMAT — no engineering markers."""
        text = "4"
        result = format_response_for_delivery(text)
        assert "FALLBACK_FORMAT" in result or "→ Answer:" in result
        assert "4" in result

    def test_gateway_path_missing_evidence_autowrapped(self):
        """Regression: Gateway path missing Evidence: is autowrapped with full contract.

        This simulates the gateway response path where an engineering response
        without Evidence: sections goes through format_response_for_delivery
        and must be autowrapped — not LIVE_RESPONSE, not ENGINEERING_RESPONSE_BLOCKED.
        """
        text = "KARPATHY: [VERIFY_PATCH] apply_ok=True syntax_ok=True verify_ok=TEST_FAILED"
        result = format_response_for_delivery(text)
        # Must NOT produce LIVE_RESPONSE header
        assert not result.startswith("KARPATHY: [LIVE_RESPONSE]"), \
            f"Gateway path produced LIVE_RESPONSE. Got: {result[:80]}"
        # Must NOT be blocked
        assert "ENGINEERING_RESPONSE_BLOCKED" not in result, \
            f"Gateway path was blocked. Got: {result[:200]}"
        # Autowrapped evidence section present
        assert "**Evidence:**" in result, \
            f"Evidence section missing. Got: {result[:300]}"
        # Values preserved
        assert "apply_ok: True" in result, f"apply_ok missing"
        assert "syntax_ok: True" in result, f"syntax_ok missing"
        assert "verify_ok: TEST_FAILED" in result, f"verify_ok missing"

    def test_previous_failing_exact_blocked(self):
        """The exact response that previously got LIVE_RESPONSE is now blocked or passes."""
        text = """KARPATHY: [VERIFY_PATCH_REAL_REPO] [3 fixes: verdict categories] [not redundant]

→ Answer:
VERIFY_PATCH_REAL_REPO_VERIFICATION_FIXED

→ Pro Verdict:

**Evidence — Verification fixes applied to verify_patch_standalone.py:**

| Fix | Lines | Before | After |
|-----|-------|--------|-------|
| Verdict category | 332-333 | Not detected | Explicit category |

**Self-Challenge:** Categories surface non-standard failures.

**Verification: VERIFIED**
**Caveats:** Test naming is a benchmark flaw.
**Confidence: HIGH**

→ Action Needed:
Rename test functions."""
        result = format_response_for_delivery(text)
        assert not result.startswith("KARPATHY: [LIVE_RESPONSE]")
        assert "REPORT_CONTRACT_REJECTED" in result or "VERIFY_PATCH_REAL_REPO" in result

    def test_evidence_present_no_structural_autowrapped(self):
        """Regression: All 5 evidence sections present but → Answer:/→ Pro Verdict: missing.
        
        This was the exact failure mode: autowrap saw all evidence sections,
        returned early without adding structural sections, gate blocked.
        Now autowrap adds structural sections even when evidence is complete.
        """
        text = """KARPATHY: [MINI_CODEX_REPORT]
Evidence:
| Metric |

**Self-Challenge:** Standard.
**Verification: VERIFIED**
**Caveats:** None.
**Confidence: HIGH**"""
        result = format_response_for_delivery(text)
        assert "ENGINEERING_RESPONSE_BLOCKED" not in result, \
            f"All-five-evidence-present case was blocked. Got:\n{result[:200]}"
        assert not result.startswith("KARPATHY: [LIVE_RESPONSE]")
        assert "→ Answer:" in result
        assert "→ Pro Verdict:" in result
        assert "→ Action Needed:" in result


class TestLiveResponseGlobalContainment:
    """Emergency invariant tests — exact previously-failing strings must NEVER return LIVE_RESPONSE."""

    INVARIANT_STRINGS = [
        "INVESTIGATION_GOVERNOR_FALSE_POSITIVE_FIXED",
        "VERIFY_PATCH_REAL_REPO_VERIFICATION_FIXED",
        "REAL_BUG_BATCH_GENERALIZATION_WEAK",
        "REPORT_GATE_FALSE_WARNING_FIXED",
    ]

    def test_emergency_invariant_no_live_response(self):
        """All previously-failing verdict strings must NOT produce LIVE_RESPONSE."""
        for verdict in self.INVARIANT_STRINGS:
            text = f"KARPATHY: [{verdict}] some content"
            result = format_response_for_delivery(text)
            assert not result.startswith("KARPATHY: [LIVE_RESPONSE]"), \
                f"FAIL: {verdict} produced LIVE_RESPONSE:\n  {result[:80]}"
            assert "Direct computation" not in result, \
                f"FAIL: {verdict} produced Direct computation"

    def test_emergency_invariant_fallback_format_ok(self):
        """FALLBACK_FORMAT is acceptable for non-engineering texts."""
        for verdict in self.INVARIANT_STRINGS:
            text = f"just {verdict} no engineering"
            result = format_response_for_delivery(text)
            # Non-engineering text can use FALLBACK_FORMAT
            if result.startswith("KARPATHY: [FALLBACK_FORMAT]"):
                continue
            # Or pass through if it looks structured
            assert "KARPATHY:" in result


class TestInvestigationGovernorHeadingNormalization:
    """Tests that governor heading normalization works for space vs underscore."""

    DISCOVERY_SECTIONS = (
        "UNKNOWN_REGISTRY\nASSUMPTION_REGISTRY\nBYPASS_REGISTRY\n"
        "ALTERNATIVE_ARCHITECTURES\nCHEAPEST_NEXT_EXPERIMENT\n"
        "EXPECTED_INFORMATION_GAIN\n"
    )
    REPORT_GATE_SECTIONS = (
        "**Evidence:** Data table\n"
        "**Self-Challenge:** Alternative considered\n"
        "**Verification: VERIFIED**\n"
        "**Caveats:** None identified\n"
        "**Confidence: HIGH**\n"
    )

    def test_confidence_level_underscore_passes(self):
        """CONFIDENCE_LEVEL exact key must be found when all sections present."""
        text = self.DISCOVERY_SECTIONS + "CONFIDENCE_LEVEL" + "\n" + self.REPORT_GATE_SECTIONS
        from codex_layer.investigation_governor import _has_discovery_sections, check_gate
        assert _has_discovery_sections(text), "CONFIDENCE_LEVEL should match"
        ok, score, reason = check_gate(text)
        assert ok, f"Full report should pass check_gate: {reason}"

    def test_confidence_level_space_normalized(self):
        """CONFIDENCE LEVEL (space) must normalize to match CONFIDENCE_LEVEL."""
        text = self.DISCOVERY_SECTIONS + "CONFIDENCE LEVEL" + "\n" + self.REPORT_GATE_SECTIONS
        from codex_layer.investigation_governor import _has_discovery_sections, check_gate
        assert _has_discovery_sections(text), "CONFIDENCE LEVEL should normalize"
        ok, score, reason = check_gate(text)
        assert ok, f"Full report with space should pass check_gate: {reason}"

    def test_missing_confidence_level_fails(self):
        """Missing CONFIDENCE_LEVEL should cause failure."""
        text = self.DISCOVERY_SECTIONS + self.REPORT_GATE_SECTIONS
        from codex_layer.investigation_governor import _has_discovery_sections
        assert not _has_discovery_sections(text), "Missing CONFIDENCE_LEVEL should fail"

    def test_governor_without_report_gate_sections_fails(self):
        """Governor sections without Report Gate evidence sections should fail check_gate."""
        text = (self.DISCOVERY_SECTIONS + "CONFIDENCE_LEVEL\n"
                "INVESTIGATION IS COMPLETE.\n")
        from codex_layer.investigation_governor import check_gate
        ok, score, reason = check_gate(text)
        assert not ok, f"Should fail: missing Report Gate evidence sections. Got: {reason}"
        assert "missing Report Gate evidence" in reason, f"Wrong reason: {reason}"

    def test_unified_report_passes_check_gate(self):
        """Full unified report (governor + report gate) must pass check_gate."""
        text = (self.DISCOVERY_SECTIONS + "CONFIDENCE_LEVEL\n" + self.REPORT_GATE_SECTIONS)
        from codex_layer.investigation_governor import check_gate
        ok, score, reason = check_gate(text)
        assert ok, f"Unified report should pass: {reason}"

"""Tests for Required Change section in repair prompts.

Verifies that EXTEND, FIX, and REMOVE classifications generate the correct
change brief, and that simple fixes omit the section (no token bloat).
"""
import sys
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

import pytest

from codex_layer.prompt import (
    _classify_change,
    _extract_error_pattern,
    _build_change_brief,
    build_prompt,
)
from codex_layer.context import BugCase, RepairContext


# =========================================================================
# Unit: _classify_change
# =========================================================================


class TestClassifyChange:
    def test_extend_from_recover(self):
        assert _classify_change("recover from char-based output-cap overflow") == "EXTEND"

    def test_extend_from_handle_is_now_fix(self):
        # "handle" removed from EXTEND set — too ambiguous
        assert _classify_change("handle empty list in process_scores") == "FIX"

    def test_extend_from_support_is_now_fix(self):
        # "support" removed — conflicts with "drop support" → REMOVE
        assert _classify_change("support new error format") == "FIX"

    def test_extend_from_detect(self):
        assert _classify_change("detect additional failure mode") == "EXTEND"

    def test_extend_from_add_is_now_fix(self):
        # "add" removed — too common in FIX commits
        assert _classify_change("add retry logic for rate limits") == "FIX"

    def test_fix_default(self):
        assert _classify_change("fix off-by-one in loop") == "FIX"

    def test_fix_ambiguous(self):
        assert _classify_change("correct typo in variable name") == "FIX"

    def test_remove_keyword(self):
        assert _classify_change("remove deprecated fallback") == "REMOVE"

    def test_remove_drop(self):
        assert _classify_change("drop support for legacy format") == "REMOVE"

    def test_empty_commit(self):
        assert _classify_change("") == "FIX"


# =========================================================================
# Unit: _extract_error_pattern
# =========================================================================


class TestExtractErrorPattern:
    def test_extracts_from_provider_error(self):
        msg = "ProviderError: maximum context length is 65536 tokens"
        result = _extract_error_pattern(msg)
        assert "maximum context length" in result

    def test_empty_message(self):
        assert _extract_error_pattern("") == ""

    def test_long_message_truncated(self):
        msg = "error:" + "x" * 200
        result = _extract_error_pattern(msg)
        assert len(result) <= 123  # 120 + ...

    def test_short_message_preserved(self):
        msg = "Division by zero"
        assert _extract_error_pattern(msg) == "Division by zero"


# =========================================================================
# Unit: _build_change_brief
# =========================================================================


class TestBuildChangeBrief:
    def test_extend_generates_brief(self):
        brief = _build_change_brief(
            "recover from char-based output-cap overflow",
            error_message="maximum context length is 65536 tokens, requested 65536 output tokens",
        )
        assert "## Required Change" in brief
        assert "EXTENDED" in brief
        assert "Missing behavior" in brief
        assert "maximum context length" in brief
        assert "Do not modify existing working logic" in brief
        # Insertion point guidance
        assert "insert_before" in brief
        assert "target_function" in brief

    def test_extend_without_error_message(self):
        brief = _build_change_brief(
            "detect new widget format",
        )
        assert "## Required Change" in brief
        assert "EXTENDED" in brief
        # No "Missing behavior" line when no error message
        assert "Missing behavior:" not in brief
        assert "Do not modify existing working logic" in brief
        # Insertion point still present
        assert "insert_before" in brief

    def test_remove_generates_brief(self):
        brief = _build_change_brief(
            "remove deprecated fallback in auth",
        )
        assert "## Required Change" in brief
        assert "REMOVING" in brief

    def test_fix_omits_brief(self):
        """FIX (default) returns empty — no additional guidance needed."""
        brief = _build_change_brief(
            "fix off-by-one in score calculation",
            error_message="process_scores returned None",
        )
        assert brief == ""

    def test_fix_empty_commit(self):
        brief = _build_change_brief("")
        assert brief == ""


# =========================================================================
# Integration: build_prompt includes Required Change for EXTEND bugs
# =========================================================================


class TestPromptWithChangeBrief:
    """Verify Required Change section appears in prompts for EXTEND bugs."""

    def _make_ctx(self):
        """Minimal RepairContext for prompt building."""
        ctx = RepairContext()
        ctx.files["module.py"] = "def existing():\n    pass\n"
        ctx.context_mode["module.py"] = "FULL_FILE"
        return ctx

    def test_extend_bug_includes_required_change(self):
        """EXTEND commit message → Required Change section in prompt."""
        ctx = self._make_ctx()
        case = BugCase(
            bug_id="test",
            commit_message="detect new error format in existing function",
            error_message="NewError: unexpected format in response",
            source_files=["module.py"],
        )
        prompt = build_prompt(case, ctx)
        assert "## Required Change" in prompt
        assert "EXTENDED" in prompt
        assert "Missing behavior" in prompt

    def test_extend_bug_mentions_error_pattern(self):
        """Error message content should appear in Required Change."""
        ctx = self._make_ctx()
        case = BugCase(
            bug_id="test",
            commit_message="detect rate limit response format",
            error_message="429 Too Many Requests: retry after 30 seconds",
            source_files=["module.py"],
        )
        prompt = build_prompt(case, ctx)
        assert "retry after 30 seconds" in prompt
        assert "## Required Change" in prompt

    def test_fix_bug_omits_required_change(self):
        """FIX commit message → no Required Change section."""
        ctx = self._make_ctx()
        case = BugCase(
            bug_id="test",
            commit_message="fix null pointer in process",
            error_message="AttributeError: 'NoneType' object has no attribute 'data'",
            source_files=["module.py"],
        )
        prompt = build_prompt(case, ctx)
        assert "## Required Change" not in prompt
        # Standard instructions should still be present
        assert "## Instructions" in prompt
        assert "Generate a patch" in prompt

    def test_remove_bug_includes_required_change(self):
        """REMOVE commit message → Required Change section."""
        ctx = self._make_ctx()
        case = BugCase(
            bug_id="test",
            commit_message="remove deprecated retry logic",
            source_files=["module.py"],
        )
        prompt = build_prompt(case, ctx)
        assert "## Required Change" in prompt
        assert "REMOVING" in prompt

    def test_extend_bug_mentions_error_pattern(self):
        """Error message content should appear in Required Change."""
        ctx = self._make_ctx()
        case = BugCase(
            bug_id="test",
            commit_message="handle rate limit response format",
            error_message="429 Too Many Requests: retry after 30 seconds",
            source_files=["module.py"],
        )
        prompt = build_prompt(case, ctx)
        assert "retry after 30 seconds" in prompt

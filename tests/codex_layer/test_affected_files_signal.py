"""Tests for affected-file signal filtering in build_prompt.

Verifies that when discovery returns multiple files, only HIGH-confidence
targeted files are listed as "Affected file(s)" in the prompt.
Support files appear separately.
"""
import sys
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

import pytest

from codex_layer.context import BugCase, RepairContext
from codex_layer.prompt import build_prompt


def _make_ctx(affected_files, support_files):
    """Build a RepairContext that simulates discovery output.
    
    Args:
        affected_files: dict of {path: content} for HIGH-confidence files
        support_files: dict of {path: content} for secondary files
    """
    ctx = RepairContext()
    for path, content in affected_files.items():
        ctx.files[path] = content
        ctx.context_mode[path] = "TARGETED_EXCERPT"
        ctx.context_metadata[path] = {
            "confidence": "HIGH",
            "original_chars": len(content),
            "included_chars": len(content),
            "selected_functions": ["target_func"],
        }
    for path, content in support_files.items():
        ctx.files[path] = content
        ctx.context_mode[path] = "FULL_FILE"
        ctx.context_metadata[path] = {}
    return ctx


class TestAffectedFilesSignal:
    """Verify that build_prompt correctly filters affected files."""

    def test_single_high_confidence_file(self):
        """One HIGH-confidence file → listed as affected, nothing else."""
        ctx = _make_ctx(
            affected_files={"agent/model_metadata.py": "def target(): pass"},
            support_files={},
        )
        case = BugCase(
            bug_id="test",
            commit_message="fix: handle edge case",
            source_files=["agent/model_metadata.py"],
        )
        prompt = build_prompt(case, ctx)
        assert "Affected file(s): agent/model_metadata.py" in prompt, (
            "HIGH-confidence file should be listed as affected"
        )
        assert "Support files:" not in prompt, (
            "No support files line when all files are affected"
        )

    def test_discovery_mixed_files(self):
        """1 HIGH-confidence + 3 support files → only first listed as affected."""
        ctx = _make_ctx(
            affected_files={"agent/model_metadata.py": "def target(): pass"},
            support_files={
                "agent/__init__.py": "# init",
                "agent/account_usage.py": "# usage",
                "agent/agent_init.py": "# agent init",
            },
        )
        case = BugCase(
            bug_id="test",
            commit_message="fix: handle edge case",
            source_files=[
                "agent/model_metadata.py",
                "agent/__init__.py",
                "agent/account_usage.py",
                "agent/agent_init.py",
            ],
        )
        prompt = build_prompt(case, ctx)

        # Affected file line should only show the high-confidence file
        assert "Affected file(s): agent/model_metadata.py" in prompt, (
            "Only HIGH-confidence file should be in affected list"
        )
        # Support files should be listed separately
        assert "Support files:" in prompt
        assert "agent/__init__.py" in prompt
        assert "agent/account_usage.py" in prompt
        assert "agent/agent_init.py" in prompt

    def test_all_support_no_high_confidence(self):
        """No HIGH-confidence files → all listed as affected (fallback)."""
        ctx = _make_ctx(
            affected_files={},
            support_files={
                "utils.py": "# utils",
                "config.py": "# config",
            },
        )
        # Simulate FULL_FILE mode for both
        for f in ["utils.py", "config.py"]:
            ctx.context_mode[f] = "FULL_FILE"
            ctx.context_metadata[f] = {}


        case = BugCase(
            bug_id="test",
            commit_message="fix: something",
            source_files=["utils.py", "config.py"],
        )
        prompt = build_prompt(case, ctx)

        # Fallback: all files listed as affected
        assert "Affected file(s): utils.py, config.py" in prompt
        assert "Support files:" not in prompt

    def test_explicit_single_file_still_works(self):
        """Single file explicit path still shows as affected."""
        ctx = _make_ctx(
            affected_files={"agent/model_metadata.py": "def target(): pass"},
            support_files={},
        )
        case = BugCase(
            bug_id="test",
            commit_message="fix: handle edge case",
            source_files=["agent/model_metadata.py"],
        )
        prompt = build_prompt(case, ctx)
        assert "Affected file(s): agent/model_metadata.py" in prompt
        assert "Support files:" not in prompt

    def test_no_context_metadata_fallback(self):
        """When metadata is empty or missing, fallback shows all files as affected."""
        ctx = RepairContext()
        ctx.files["file_a.py"] = "# content"
        ctx.files["file_b.py"] = "# content"
        # No context_mode or context_metadata set
        case = BugCase(
            bug_id="test",
            commit_message="fix: something",
            source_files=["file_a.py", "file_b.py"],
        )
        prompt = build_prompt(case, ctx)
        assert "Affected file(s): file_a.py, file_b.py" in prompt
        assert "Support files:" not in prompt

"""Tests for support-file prompt filter V2 — only affected files get full content."""
import sys
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

import pytest

from codex_layer.context import BugCase, RepairContext
from codex_layer.prompt import build_prompt


class TestSupportFileFilterV2:
    def test_only_affected_files_get_full_content(self):
        """Only HIGH-confidence TARGETED_EXCERPT files get full content."""
        ctx = RepairContext()
        # Target file (HIGH confidence - affected)
        ctx.files["agent/model_metadata.py"] = "def target():\n    pass\n"
        ctx.context_mode["agent/model_metadata.py"] = "TARGETED_EXCERPT"
        ctx.context_metadata["agent/model_metadata.py"] = {
            "confidence": "HIGH", "original_chars": 5000, "included_chars": 3000,
        }
        # FULL_FILE support file (should be stubbed)
        ctx.files["agent/account_usage.py"] = "# large file\n" * 200
        ctx.context_mode["agent/account_usage.py"] = "FULL_FILE"
        ctx.context_metadata["agent/account_usage.py"] = {}
        # Another HIGH-confidence file (also affected - should be full)
        ctx.files["agent/agent_init.py"] = "def init():\n    pass\n"
        ctx.context_mode["agent/agent_init.py"] = "TARGETED_EXCERPT"
        ctx.context_metadata["agent/agent_init.py"] = {
            "confidence": "HIGH", "original_chars": 1000, "included_chars": 500,
        }
        case = BugCase(
            bug_id="test",
            commit_message="fix: handle empty list",
            source_files=["agent/model_metadata.py", "agent/account_usage.py", "agent/agent_init.py"],
        )
        prompt = build_prompt(case, ctx)
        # Primary affected file has full content
        assert "## File: agent/model_metadata.py" in prompt
        assert "def target()" in prompt
        # FULL_FILE support file is stubbed
        assert "## Support file: agent/account_usage.py" in prompt
        assert "Content omitted" in prompt
        assert "large file" not in prompt
        # Another HIGH-confidence file ALSO gets full content
        assert "## File: agent/agent_init.py" in prompt
        assert "def init()" in prompt

    def test_all_full_file_with_affected_target(self):
        """When there IS an affected target, FULL_FILE support files get stubs."""
        ctx = RepairContext()
        # Affected target
        ctx.files["main.py"] = "def main():\n    pass\n"
        ctx.context_mode["main.py"] = "TARGETED_EXCERPT"
        ctx.context_metadata["main.py"] = {"confidence": "HIGH"}
        # FULL_FILE support
        ctx.files["utils.py"] = "# utils code\n"
        ctx.context_mode["utils.py"] = "FULL_FILE"
        ctx.context_metadata["utils.py"] = {}
        case = BugCase(
            bug_id="test",
            commit_message="fix: main",
            source_files=["main.py", "utils.py"],
        )
        prompt = build_prompt(case, ctx)
        assert "## File: main.py" in prompt
        assert "## Support file: utils.py" in prompt

    def test_no_affected_target_fallback(self):
        """When no affected targets exist, all files get full content (fallback)."""
        ctx = RepairContext()
        ctx.files["a.py"] = "def a():\n    pass\n"
        ctx.context_mode["a.py"] = "FULL_FILE"
        ctx.context_metadata["a.py"] = {}
        ctx.files["b.py"] = "def b():\n    pass\n"
        ctx.context_mode["b.py"] = "FULL_FILE"
        ctx.context_metadata["b.py"] = {}
        case = BugCase(
            bug_id="test",
            commit_message="fix: something",
            source_files=["a.py", "b.py"],
        )
        prompt = build_prompt(case, ctx)
        assert "## File: a.py" in prompt
        assert "## File: b.py" in prompt
        assert "Support file:" not in prompt

    def test_mixed_confidence_affected_only(self):
        """MIXED: only HIGH-confidence targets have full content, everything else stubbed."""
        ctx = RepairContext()
        # HIGH confidence - affected
        ctx.files["src/main.py"] = "def main():\n    pass\n"
        ctx.context_mode["src/main.py"] = "TARGETED_EXCERPT"
        ctx.context_metadata["src/main.py"] = {"confidence": "HIGH"}
        # LOW confidence - NOT affected
        ctx.files["src/utils.py"] = "# large file\n" * 300
        ctx.context_mode["src/utils.py"] = "TARGETED_EXCERPT"
        ctx.context_metadata["src/utils.py"] = {"confidence": "LOW"}
        # FULL_FILE - NOT affected
        ctx.files["src/config.py"] = "# config\n"
        ctx.context_mode["src/config.py"] = "FULL_FILE"
        ctx.context_metadata["src/config.py"] = {}
        case = BugCase(
            bug_id="test",
            commit_message="fix: main edge case",
            source_files=["src/main.py", "src/utils.py", "src/config.py"],
        )
        prompt = build_prompt(case, ctx)
        assert "## File: src/main.py" in prompt
        assert "def main()" in prompt
        assert "## Support file: src/utils.py" in prompt
        assert "## Support file: src/config.py" in prompt

    def test_empty_affected_list_no_crash(self):
        """No files in context at all — doesn't crash."""
        ctx = RepairContext()
        case = BugCase(
            bug_id="test",
            commit_message="fix: something",
            source_files=[],
        )
        prompt = build_prompt(case, ctx)
        assert "## Bug Context" in prompt  # Header should still appear

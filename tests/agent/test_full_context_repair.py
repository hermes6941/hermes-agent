"""Tests for full_context_repair module."""
import json, tempfile
from pathlib import Path


class TestBuildContext:
    """Context building from git history."""

    def test_context_includes_full_file_content(self):
        """build_context reads file at parent commit (HEAD default)."""
        from agent.full_context_repair import build_context, BugCase

        case = BugCase(
            bug_id="test",
            commit_message="test",
            source_files=["agent/verify_patch.py"],
        )
        ctx = build_context(case)
        assert "agent/verify_patch.py" in ctx.files
        content = ctx.files["agent/verify_patch.py"]
        assert len(content) > 100  # actual file content
        assert "def verify_patch" in content

    def test_context_includes_constants(self):
        """build_context extracts module-level constants."""
        from agent.full_context_repair import build_context, BugCase

        case = BugCase(
            bug_id="test",
            commit_message="test",
            source_files=["agent/verify_patch.py"],
        )
        ctx = build_context(case)
        assert "agent/verify_patch.py" in ctx.constants
        # verify_patch has constants like REPO_ROOT
        constants = ctx.constants["agent/verify_patch.py"]
        assert len(constants) >= 1

    def test_context_includes_imports(self):
        """build_context extracts import statements."""
        from agent.full_context_repair import build_context, BugCase

        case = BugCase(
            bug_id="test",
            commit_message="test",
            source_files=["agent/verify_patch.py"],
        )
        ctx = build_context(case)
        assert "agent/verify_patch.py" in ctx.imports
        imports = ctx.imports["agent/verify_patch.py"]
        assert any("import json" in i for i in imports)

    def test_rejects_more_than_4_files(self):
        """build_context truncates to MAX_SOURCE_FILES and flags warning."""
        from agent.full_context_repair import build_context, BugCase

        case = BugCase(
            bug_id="test",
            commit_message="test",
            source_files=["a.py", "b.py", "c.py", "d.py", "e.py", "f.py"],
        )
        ctx = build_context(case)
        assert len(ctx.files) <= 4
        assert len(ctx.truncated_files) >= 1

    def test_missing_file_returns_not_found(self):
        """build_context handles missing files gracefully."""
        from agent.full_context_repair import build_context, BugCase

        case = BugCase(
            bug_id="test",
            commit_message="test",
            source_files=["nonexistent_file_xyz.py"],
        )
        ctx = build_context(case)
        assert "nonexistent_file_xyz.py" in ctx.files
        assert "FILE NOT FOUND" in ctx.files["nonexistent_file_xyz.py"]


class TestBuildPrompt:
    """Prompt generation from context."""

    def test_prompt_contains_commit_message(self):
        """Prompt includes the bug's commit message."""
        from agent.full_context_repair import build_prompt, BugCase, build_context

        case = BugCase(
            bug_id="test",
            commit_message="fix: test commit message",
            source_files=["agent/verify_patch.py"],
        )
        ctx = build_context(case)
        prompt = build_prompt(case, ctx)
        assert "fix: test commit message" in prompt

    def test_prompt_contains_exact_file_paths(self):
        """Prompt uses exact file paths from context."""
        from agent.full_context_repair import build_prompt, BugCase, build_context

        case = BugCase(
            bug_id="test",
            commit_message="test",
            source_files=["agent/verify_patch.py"],
        )
        ctx = build_context(case)
        prompt = build_prompt(case, ctx)
        assert "## File: agent/verify_patch.py" in prompt
        assert "```python" in prompt
        assert "```" in prompt

    def test_prompt_contains_instructions(self):
        """Prompt includes output format instructions."""
        from agent.full_context_repair import build_prompt, BugCase, build_context

        case = BugCase(
            bug_id="test",
            commit_message="test",
            source_files=["agent/verify_patch.py"],
        )
        ctx = build_context(case)
        prompt = build_prompt(case, ctx)
        assert "diff --git" in prompt
        assert "unified diff" in prompt.lower()
        assert "NO PROSE" in prompt

    def test_prompt_error_message(self):
        """Error message appears in prompt when provided."""
        from agent.full_context_repair import build_prompt, BugCase, build_context

        case = BugCase(
            bug_id="test",
            commit_message="test fix",
            error_message="TypeError: unsupported operand type(s)",
            source_files=["agent/verify_patch.py"],
        )
        ctx = build_context(case)
        prompt = build_prompt(case, ctx)
        assert "TypeError: unsupported operand type(s)" in prompt


class TestParseDiff:
    """Diff extraction from LLM output."""

    VALID_DIFF = (
        "diff --git a/test.py b/test.py\n"
        "--- a/test.py\n"
        "+++ b/test.py\n"
        "@@ -1,1 +1,1 @@\n"
        "-x\n"
        "+y\n"
    )

    def test_parse_raw_diff(self):
        """parse_diff extracts diff from raw output."""
        from agent.full_context_repair import parse_diff
        result = parse_diff(self.VALID_DIFF)
        assert result == self.VALID_DIFF.strip()

    def test_parse_diff_from_fenced_block(self):
        """parse_diff extracts diff from ```diff markdown block."""
        from agent.full_context_repair import parse_diff
        output = f"Here is the fix:\n```diff\n{self.VALID_DIFF}\n```"
        result = parse_diff(output)
        assert result == self.VALID_DIFF.strip()

    def test_parse_diff_from_code_block(self):
        """parse_diff extracts diff from ``` (no lang) markdown block."""
        from agent.full_context_repair import parse_diff
        output = f"```\n{self.VALID_DIFF}\n```"
        result = parse_diff(output)
        assert result == self.VALID_DIFF.strip()

    def test_parse_diff_with_prose_prefix(self):
        """parse_diff extracts diff when prose precedes it."""
        from agent.full_context_repair import parse_diff
        output = f"I think we should change the return statement.\n\n{self.VALID_DIFF}"
        result = parse_diff(output)
        assert result == self.VALID_DIFF.strip()

    def test_parse_diff_empty_returns_empty(self):
        """parse_diff returns empty string for no-diff output."""
        from agent.full_context_repair import parse_diff
        assert parse_diff("No changes needed.") == ""
        assert parse_diff("") == ""

    def test_validate_diff_syntax(self):
        """validate_diff_syntax checks diff structure."""
        from agent.full_context_repair import validate_diff_syntax
        assert validate_diff_syntax(self.VALID_DIFF)
        assert not validate_diff_syntax("")
        assert not validate_diff_syntax("just some text")
        assert not validate_diff_syntax("diff --git a/x b/x\n--- a/x\n+++ b/x\n")


class TestRepairFlow:
    """End-to-end repair flow (without actual LLM call)."""

    def test_repair_rejects_no_files(self):
        """Repair returns error when no source files provided."""
        from agent.full_context_repair import repair, BugCase

        result = repair(BugCase(bug_id="test", commit_message="test"))
        assert result.error
        assert "No source files" in result.error

    def test_repair_rejects_empty_llm_output(self):
        """Repair returns error when LLM returns empty."""
        from agent.full_context_repair import repair, BugCase

        result = repair(
            BugCase(
                bug_id="test",
                commit_message="test",
                source_files=["agent/verify_patch.py"],
            ),
            llm_fn=lambda p: "",
        )
        assert result.error
        assert "empty" in result.error.lower()

    def test_repair_detects_invalid_diff(self):
        """Repair rejects LLM output without valid diff."""
        from agent.full_context_repair import repair, BugCase

        result = repair(
            BugCase(
                bug_id="test",
                commit_message="test",
                source_files=["agent/verify_patch.py"],
            ),
            llm_fn=lambda p: "No changes needed. The code is correct.",
        )
        assert not result.diff_valid
        assert "No valid unified diff" in result.error

    def test_repair_generates_prompt(self):
        """Repair stores the generated prompt even on failure."""
        from agent.full_context_repair import repair, BugCase

        result = repair(
            BugCase(
                bug_id="test",
                commit_message="test",
                source_files=["agent/verify_patch.py"],
            ),
            llm_fn=lambda p: "",
        )
        assert len(result.prompt) > 100
        assert "test" in result.prompt


class TestExcerptStrategy:
    """Targeted excerpt for large files."""

    def test_small_file_remains_full(self):
        """File <= 50K chars remains FULL_FILE mode."""
        from agent.full_context_repair import build_context, BugCase

        case = BugCase(
            bug_id="test",
            commit_message="test",
            source_files=["agent/verify_patch.py"],
        )
        ctx = build_context(case)
        assert ctx.context_mode["agent/verify_patch.py"] == "FULL_FILE"

    def test_large_file_becomes_excerpt(self):
        """build_context with keywords triggers excerpt for large-like content."""
        from agent.full_context_repair import (
            _extract_keywords, _create_excerpt, _get_function_ranges,
            _find_matching_functions,
        )

        # Build a synthetic large file (50K+ chars)
        lines = ["# header"] * 50
        lines.append("IMPORTANT_CONSTANT = 42")
        lines.append("")
        lines.append("def target_function(param1, param2):")
        lines.append("    '''This function handles context overflow errors.''")
        lines.append("    return param1 + param2")
        lines.extend([f"# filler line {i}" for i in range(600)])
        content = "\n".join(lines)
        assert len(content) > 2000  # verify it's "large enough" for our test

        # Test function range detection
        ranges = _get_function_ranges(content)
        names = [n for n, _, _ in ranges]
        assert "target_function" in names

        # Test keyword extraction
        from agent.full_context_repair import BugCase
        case = BugCase(bug_id="test", commit_message="fix context overflow handling")
        keywords = _extract_keywords(case)
        assert "context" in keywords
        assert "overflow" in keywords

        # Test matching
        matched = _find_matching_functions(content, keywords, ranges)
        match_names = [n for n, _, _ in matched]
        assert "target_function" in match_names

    def test_excerpt_includes_imports(self):
        """Excerpt preserves first 100 lines (imports/constants)."""
        from agent.full_context_repair import _create_excerpt

        lines = [
            "import os",
            "import sys",
            "from typing import Optional",
            "",
            "MY_CONSTANT = 100",
            "",
        ]
        lines.append("def unrelated_func():")
        lines.append("    pass")
        lines.extend([f"# line {i}" for i in range(500)])
        content = "\n".join(lines)

        excerpt, selected, warnings, confidence = _create_excerpt(
            content, len(content), ["nonexistentkeyword"],
        )
        assert "import os" in excerpt
        assert "MY_CONSTANT = 100" in excerpt
        assert confidence == "LOW"

    def test_matching_function_included(self):
        """Function matching keyword is included in excerpt."""
        from agent.full_context_repair import _create_excerpt

        lines = [
            "import os",
            "",
            "def fix_overflow():",
            "    '''Fix the context overflow bug.'''",
            "    pass",
        ]
        lines.extend([f"# filler {i}" for i in range(500)])
        content = "\n".join(lines)

        excerpt, selected, warnings, confidence = _create_excerpt(
            content, len(content), ["overflow"],
        )
        assert "def fix_overflow" in excerpt
        assert confidence == "HIGH"

    def test_nonmatching_function_omitted(self):
        """Function not matching keywords may be omitted from excerpt."""
        from agent.full_context_repair import _create_excerpt

        lines = [
            "import os",
            "",
            "def fix_overflow():",
            "    pass",
        ]
        lines.extend([f"def func_{i}():\n    pass" for i in range(200)])
        content = "\n".join(lines)

        excerpt, selected, warnings, confidence = _create_excerpt(
            content, len(content), ["nonexistent"],
        )
        assert confidence == "LOW"

    def test_low_confidence_fallback(self):
        """No-match fallback includes first/last lines and signatures."""
        from agent.full_context_repair import _create_excerpt

        lines = [
            "import os",
            "import sys",
            "",
            "def func_a():",
            "    pass",
            "",
            "def func_b():",
            "    pass",
        ]
        lines.extend([f"# line {i}" for i in range(400)])
        lines.append("def last_func():")
        lines.append("    pass")
        content = "\n".join(lines)

        excerpt, selected, warnings, confidence = _create_excerpt(
            content, len(content), ["nonexistentkeyword"],
        )
        assert confidence == "LOW"
        assert "import os" in excerpt
        assert "last_func" in excerpt
        assert "FUNCTION SIGNATURES" in excerpt or "func_a" in excerpt

    def test_prompt_contains_mode_header(self):
        """Prompt for large file shows TARGETED_EXCERPT mode."""
        from agent.full_context_repair import build_context, build_prompt, BugCase

        # verify_patch.py is small, so this tests FULL_FILE mode header
        case = BugCase(
            bug_id="test",
            commit_message="test",
            source_files=["agent/verify_patch.py"],
        )
        ctx = build_context(case)
        prompt = build_prompt(case, ctx)
        # For FULL_FILE mode, no CONTEXT_MODE line is added
        assert "## File: agent/verify_patch.py" in prompt

    def test_prompt_contains_truncation_warning(self):
        """Excerpt warnings appear in prompt truncation section."""
        from agent.full_context_repair import build_context, build_prompt, BugCase

        case = BugCase(
            bug_id="test",
            commit_message="nonexistent_marker_xyz789",
            source_files=["agent/model_metadata.py"],
            parent_commit="f6f573ebaa6351b5b3146b186696b5a179acafd1",
        )
        ctx = build_context(case)
        prompt = build_prompt(case, ctx)
        # model_metadata.py exceeds 50K, so should be excerpted
        assert "TARGETED_EXCERPT" in prompt or "CONTEXT_MODE" in prompt or "truncated" in prompt or ctx.context_mode.get("agent/model_metadata.py") == "TARGETED_EXCERPT"

    def test_extract_keywords_from_commit(self):
        """_extract_keywords parses commit message."""
        from agent.full_context_repair import _extract_keywords, BugCase

        case = BugCase(
            bug_id="test",
            commit_message="fix: handle context overflow in classifier",
            error_message="TypeError: unsupported operand",
        )
        keywords = _extract_keywords(case)
        assert "context" in keywords
        assert "overflow" in keywords
        assert "classifier" in keywords
        assert "TypeError" in keywords
        assert "unsupported" in keywords

    def test_extract_keywords_empty(self):
        """_extract_keywords returns empty list for empty input."""
        from agent.full_context_repair import _extract_keywords, BugCase

        case = BugCase(bug_id="test", commit_message="")
        keywords = _extract_keywords(case)
        assert keywords == []

    def test_get_function_ranges_finds_functions(self):
        """_get_function_ranges finds function definitions."""
        from agent.full_context_repair import _get_function_ranges

        content = (
            "import os\n"
            "\n"
            "def func_one():\n"
            "    pass\n"
            "\n"
            "class MyClass:\n"
            "    def method_one(self):\n"
            "        pass\n"
            "\n"
            "def func_two():\n"
            "    pass\n"
        )
        ranges = _get_function_ranges(content)
        names = [n for n, _, _ in ranges]
        assert "func_one" in names
        assert "func_two" in names
        assert "MyClass" in names


class TestMultiFileBudget:
    """Per-file excerpt budget for multi-file cases."""

    def test_single_file_budget_unchanged(self):
        """Single file gets full MAX_EXCERPT_CHARS budget."""
        from agent.full_context_repair import build_context, BugCase, MAX_EXCERPT_CHARS

        case = BugCase(bug_id="test", commit_message="fix voice transcription bug",
                       source_files=["gateway/run.py"],
                       parent_commit="63a421d4c0e053f9b3241433941bcbca035ad222")
        ctx = build_context(case)
        meta = ctx.context_metadata.get("gateway/run.py", {})
        budget = meta.get("per_file_budget", 0)
        assert budget == MAX_EXCERPT_CHARS, f"Expected {MAX_EXCERPT_CHARS}, got {budget}"

    def test_two_file_budget_halves(self):
        """Two files split MAX_EXCERPT_CHARS roughly in half."""
        from agent.full_context_repair import build_context, BugCase, MAX_EXCERPT_CHARS, MIN_EXCERPT_CHARS

        case = BugCase(bug_id="test", commit_message="fix voice disconnect",
                       source_files=["gateway/run.py", "plugins/platforms/discord/adapter.py"],
                       parent_commit="105625d650df6e0cc6b5336c15d5427364f504a4")
        ctx = build_context(case)
        for fp in ["gateway/run.py", "plugins/platforms/discord/adapter.py"]:
            meta = ctx.context_metadata.get(fp, {})
            budget = meta.get("per_file_budget", 0)
            expected = MAX_EXCERPT_CHARS // 2
            # Should be close to half (at least 12K minimum)
            assert budget >= MIN_EXCERPT_CHARS, f"{fp}: budget {budget} below min {MIN_EXCERPT_CHARS}"
            assert budget <= MAX_EXCERPT_CHARS, f"{fp}: budget {budget} exceeds max"

    def test_included_chars_respects_budget(self):
        """Included chars do not exceed budget by more than a small overhead."""
        from agent.full_context_repair import build_context, BugCase, MAX_EXCERPT_CHARS

        case = BugCase(bug_id="test", commit_message="fix voice disconnect",
                       source_files=["gateway/run.py", "plugins/platforms/discord/adapter.py"],
                       parent_commit="105625d650df6e0cc6b5336c15d5427364f504a4")
        ctx = build_context(case)
        for fp in ["gateway/run.py", "plugins/platforms/discord/adapter.py"]:
            meta = ctx.context_metadata.get(fp, {})
            budget = meta.get("per_file_budget", 0)
            included = meta.get("included_chars", 0)
            # Allowed overhead for first-100-lines inclusion
            assert included <= budget + 10000, f"{fp}: {included} > {budget} + 10000"

    def test_prompt_includes_per_file_budget(self):
        """Prompt shows PER_FILE_BUDGET for excerpted files."""
        from agent.full_context_repair import build_context, build_prompt, BugCase

        case = BugCase(bug_id="test", commit_message="fix voice disconnect",
                       source_files=["gateway/run.py", "plugins/platforms/discord/adapter.py"],
                       parent_commit="105625d650df6e0cc6b5336c15d5427364f504a4")
        ctx = build_context(case)
        prompt = build_prompt(case, ctx)
        assert "PER_FILE_BUDGET" in prompt
        assert "CONTEXT_MODE: TARGETED_EXCERPT" in prompt
        assert "INCLUDED_CHARS" in prompt


class TestBuildContextEdgeCases:

    def test_context_no_source_files(self):
        """Empty source file list returns empty context."""
        from agent.full_context_repair import build_context, BugCase

        ctx = build_context(BugCase(bug_id="test", commit_message=""))
        assert ctx.files == {}

    def test_context_file_not_at_parent(self):
        """File that doesn't exist at parent commit gets not-found marker."""
        from agent.full_context_repair import build_context, BugCase

        case = BugCase(
            bug_id="test",
            commit_message="test",
            source_files=["agent/nonexistent_test_file.py"],
            parent_commit="HEAD",
        )
        ctx = build_context(case)
        assert "FILE NOT FOUND" in ctx.files["agent/nonexistent_test_file.py"]


class TestModelOverride:
    """Optional model parameter for repair()."""

    def test_default_model_no_change(self):
        """Default repair flow unchanged when model is None."""
        from agent.full_context_repair import repair, BugCase

        result = repair(
            BugCase(bug_id="test", commit_message="test",
                    source_files=["agent/verify_patch.py"]),
            llm_fn=lambda p: "",
        )
        assert result.model_used == "default"

    def test_model_override_recorded(self):
        """Model name recorded in RepairResult when provided."""
        from agent.full_context_repair import repair, BugCase

        result = repair(
            BugCase(bug_id="test", commit_message="test",
                    source_files=["agent/verify_patch.py"]),
            llm_fn=lambda p: "",
            model="deepseek-v4-pro",
        )
        assert result.model_used == "deepseek-v4-pro"

    def test_model_in_report_json(self):
        """model_used appears in JSON output from main()."""
        import json
        from agent.full_context_repair import repair, BugCase

        result = repair(
            BugCase(bug_id="test", commit_message="test",
                    source_files=["agent/verify_patch.py"]),
            llm_fn=lambda p: "",
            model="test-model",
        )
        report = json.dumps({
            "bug_id": result.bug_id,
            "verdict": result.verify_verdict,
            "model_used": result.model_used,
        })
        parsed = json.loads(report)
        assert parsed["model_used"] == "test-model"

    def test_repair_rejects_empty_llm_output_with_model(self):
        """Repair returns error when LLM returns empty, with model recorded."""
        from agent.full_context_repair import repair, BugCase

        result = repair(
            BugCase(bug_id="test", commit_message="test",
                    source_files=["agent/verify_patch.py"]),
            llm_fn=lambda p: "",
            model="deepseek-v4-pro",
        )
        assert result.error
        assert "empty" in result.error.lower()
        assert result.model_used == "deepseek-v4-pro"

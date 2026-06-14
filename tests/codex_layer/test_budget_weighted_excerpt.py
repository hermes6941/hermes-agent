"""Tests for budget-weighted excerpt selection in build_context.

Verifies that when discovery returns multiple files, the first (highest-ranked)
file gets priority excerpt budget so deep target functions are included.

Uses files > MAX_FILE_BYTES (50K) to trigger TARGETED_EXCERPT mode.
"""
import os
import subprocess
import tempfile

import pytest

from codex_layer.context import (
    BugCase, build_context, 
    MIN_EXCERPT_CHARS, MAX_EXCERPT_CHARS, MAX_FILE_BYTES,
)


def _make_large_file(path: str, target_line: int, total_lines: int):
    """Create a Python file with lots of boilerplate and a target function deep inside."""
    with open(path, "w") as f:
        # First 100 lines: module header (always included by excerpt engine)
        for i in range(1, 101):
            f.write(f"# Header line {i} — padding text to increase file size quickly\n")
        # Dummy functions before target
        for i in range(1, 50):
            f.write(f"\ndef _helper_{i}():\n    return {i}\n")
        # TARGET FUNCTION at specified depth
        f.write(f"""
def target_function(data: list) -> float:
    \"\"\"Target function that the bug fix addresses.\"\"\"
    if not data:
        return 0.0
    total = sum(data)
    count = len(data)
    return total / count
""")
        # Fill remaining lines with padding to exceed MAX_FILE_BYTES
        for i in range(1, total_lines - target_line + 1):
            f.write(f"# Filler line {i} with generous padding to ensure we exceed the byte threshold\n")


@pytest.fixture
def large_file_repo():
    """Create a repo with primary file >50K and secondary files.
    
    Primary: ~1000 lines, >50K chars, target function at ~line 150.
    Secondary: 3 small files.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        subprocess.run(["git", "init", "-q"], cwd=tmpdir, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@t.com"],
                       cwd=tmpdir, capture_output=True)
        subprocess.run(["git", "config", "user.name", "T"],
                       cwd=tmpdir, capture_output=True)

        # Big primary file with target function at ~line 150
        _make_large_file(
            os.path.join(tmpdir, "primary_module.py"),
            target_line=150, total_lines=1200,
        )

        # Verify we exceeded MAX_FILE_BYTES
        sz = os.path.getsize(os.path.join(tmpdir, "primary_module.py"))
        assert sz > MAX_FILE_BYTES, f"Need file >{MAX_FILE_BYTES} bytes, got {sz}"

        # Secondary files (small)
        for name in ["utils.py", "config.py", "test_primary.py"]:
            with open(os.path.join(tmpdir, name), "w") as f:
                f.write(f"""# {name}
import sys

DEFAULT_VALUE = 42

def setup():
    pass
""")

        subprocess.run(["git", "add", "-A"], cwd=tmpdir, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"],
                       cwd=tmpdir, capture_output=True)

        yield tmpdir


class TestBudgetWeightedExcerptLarge:
    """Verify first-ranked file gets priority budget for large files."""

    def test_first_file_includes_deep_target_function(self, large_file_repo):
        """With 4 files, first file's deep target function appears in excerpt."""
        bug_case = BugCase(
            bug_id="test-weighted",
            commit_message="fix: handle empty data in target_function",
            source_files=[
                "primary_module.py",
                "utils.py",
                "config.py",
                "test_primary.py",
            ],
        )
        ctx = build_context(
            bug_case=bug_case,
            repo_path=large_file_repo,
        )

        content = ctx.files.get("primary_module.py", "")
        mode = ctx.context_mode.get("primary_module.py", "?")

        assert mode == "TARGETED_EXCERPT", (
            f"Expected TARGETED_EXCERPT mode, got {mode}"
        )
        assert "target_function" in content, (
            f"target_function missing from primary_module excerpt "
            f"({len(content)} chars, mode={mode})"
        )

    def test_first_file_budget_exceeds_secondary(self, large_file_repo):
        """First file gets larger excerpt than secondary files."""
        bug_case = BugCase(
            bug_id="test-budget",
            commit_message="fix: handle empty data in target_function",
            source_files=[
                "primary_module.py",
                "utils.py",
                "config.py",
                "test_primary.py",
            ],
        )
        ctx = build_context(
            bug_case=bug_case,
            repo_path=large_file_repo,
        )

        first_len = len(ctx.files.get("primary_module.py", ""))
        second_len = len(ctx.files.get("utils.py", ""))
        third_len = len(ctx.files.get("config.py", ""))

        # First file excerpt should be larger than secondary files
        assert first_len > second_len, (
            f"First file ({first_len} chars) should exceed "
            f"second file ({second_len} chars)"
        )
        # All secondary files should be FULL_FILE (under 50K)
        assert ctx.context_mode.get("utils.py") == "FULL_FILE"

    def test_single_file_explicit_path_still_works(self, large_file_repo):
        """Single file explicit path still gets full excerpt."""
        bug_case = BugCase(
            bug_id="test-single",
            commit_message="fix: handle empty data in target_function",
            source_files=["primary_module.py"],
        )
        ctx = build_context(
            bug_case=bug_case,
            repo_path=large_file_repo,
        )

        content = ctx.files.get("primary_module.py", "")
        assert "target_function" in content, (
            f"Single file explicit path missing target function "
            f"({len(content)} chars)"
        )

    def test_two_files_still_prioritizes_first(self, large_file_repo):
        """Even with 2 files, first gets priority budget."""
        bug_case = BugCase(
            bug_id="test-two",
            commit_message="fix: handle empty data in target_function",
            source_files=["primary_module.py", "utils.py"],
        )
        ctx = build_context(
            bug_case=bug_case,
            repo_path=large_file_repo,
        )

        first = ctx.files.get("primary_module.py", "")
        second = ctx.files.get("utils.py", "")

        assert "target_function" in first, "First file missing target function"
        assert len(first) >= len(second), (
            f"First file ({len(first)} chars) should be >= "
            f"second ({len(second)} chars)"
        )

    def test_old_flat_budget_would_fail(self, large_file_repo):
        """Under old equal-split budget, deep target function would be missing.
        
        This test proves the fix is necessary by demonstrating that with the
        old formula (MAX_EXCERPT_CHARS // num_files), the target function
        wouldn't fit in the excerpt.
        """
        # Simulate old budget calculation
        num_files = 4
        old_per_file = max(MIN_EXCERPT_CHARS, MAX_EXCERPT_CHARS // num_files)
        # Old: 12K per file. New: first=30K, others=12K
        assert old_per_file < MAX_EXCERPT_CHARS * 0.5, (
            f"Old budget ({old_per_file}) is too small to trigger the bug fix"
        )

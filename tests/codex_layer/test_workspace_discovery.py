"""Tests for codex_layer/workspace_discovery and integration with context.py.

Tests use temp dir fixtures with git repos and Python files.
"""
import os
import subprocess
import tempfile

import pytest

from codex_layer.workspace_discovery import (
    discover_files,
    _extract_traceback_files,
    _extract_imports_from_file,
    _rank_files,
    _list_repo_files,
    _is_test_file,
    TRACEBACK_FILE_PATTERN,
)
from codex_layer.context import BugCase, build_context


# =========================================================================
# Fixtures
# =========================================================================


@pytest.fixture
def git_repo():
    """Create a temp git repo with Python source files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Init git
        subprocess.run(["git", "init"], cwd=tmpdir, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@test.com"],
            cwd=tmpdir, capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "Test"],
            cwd=tmpdir, capture_output=True,
        )

        # Create source file
        src_path = os.path.join(tmpdir, "calculator.py")
        with open(src_path, "w") as f:
            f.write("""\
def divide(a: float, b: float) -> float:
    \"\"\"Divide two numbers.\"\"\"
    assert b != 0, "Division by zero"
    return a / b


def process_scores(scores: list) -> float:
    \"\"\"Calculate average score.\"\"\"
    total = 0
    for i in range(len(scores)):
        total += scores[i]
    return divide(total, len(scores))
""")

        # Create test file
        test_path = os.path.join(tmpdir, "test_calculator.py")
        with open(test_path, "w") as f:
            f.write("""\
import sys
from calculator import process_scores


def test_empty_scores():
    \"\"\"Calling process_scores([]) should handle zero.\"\"\"
    sys.path.insert(0, ".")
    from calculator import process_scores
    result = process_scores([])
    assert result == 0.0
""")

        # Create a utility module
        utils_path = os.path.join(tmpdir, "utils.py")
        with open(utils_path, "w") as f:
            f.write("""\
import math
from typing import List


def safe_average(values: List[float]) -> float:
    if not values:
        return 0.0
    return sum(values) / len(values)
""")

        # Create an unrelated source file
        other_path = os.path.join(tmpdir, "formatter.py")
        with open(other_path, "w") as f:
            f.write("""\
def format_result(value: float) -> str:
    return f"{value:.2f}"
""")

        # Also create an __init__.py for package test
        init_path = os.path.join(tmpdir, "__init__.py")
        with open(init_path, "w") as f:
            f.write("# package\n")

        # Git add and commit
        subprocess.run(["git", "add", "-A"], cwd=tmpdir, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "init"],
            cwd=tmpdir, capture_output=True,
        )

        yield tmpdir


@pytest.fixture
def non_git_dir():
    """Create a temp dir WITHOUT git (tests find fallback)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create some Python files
        for filename in ["module_a.py", "module_b.py", "test_module_a.py"]:
            path = os.path.join(tmpdir, filename)
            with open(path, "w") as f:
                f.write(f"# {filename}\n")
        # Also create some non-Python files
        for filename in ["data.csv", "config.json"]:
            path = os.path.join(tmpdir, filename)
            with open(path, "w") as f:
                f.write("x\n")
        yield tmpdir


@pytest.fixture
def sample_traceback():
    return """\
Traceback (most recent call last):
  File "/workspace/calculator.py", line 10, in process_scores
    return divide(total, len(scores))
           ^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/workspace/calculator.py", line 2, in divide
    assert b != 0, "Division by zero"
           ^^^^^^
AssertionError: Division by zero
"""


# =========================================================================
# Unit tests: _extract_traceback_files
# =========================================================================


class TestExtractTracebackFiles:
    def test_extracts_from_standard_traceback(self, sample_traceback):
        files = _extract_traceback_files(sample_traceback)
        assert len(files) >= 1
        assert files[0].endswith("calculator.py")
        # Deduplicated: same file appears on 2 lines
        assert len(files) == 1

    def test_empty_traceback_returns_empty(self):
        assert _extract_traceback_files("") == []
        assert _extract_traceback_files("No error") == []

    def test_multiple_files_in_traceback(self):
        tb = """\
  File "/workspace/main.py", line 10, in run
    return helper.process(data)
  File "/workspace/helper.py", line 5, in process
    return transform(item)
  File "/workspace/transform.py", line 2, in transform
    return value * 2
"""
        files = _extract_traceback_files(tb)
        assert len(files) == 3
        assert files == [
            "/workspace/main.py",
            "/workspace/helper.py",
            "/workspace/transform.py",
        ]

    def test_single_quote_traceback(self):
        tb = "  File '/tmp/bug.py', line 3, in foo"
        files = _extract_traceback_files(tb)
        assert len(files) == 1
        assert files[0] == "/tmp/bug.py"


# =========================================================================
# Unit tests: _is_test_file
# =========================================================================


class TestIsTestFile:
    def test_detects_test_prefix(self):
        assert _is_test_file("test_foo.py") is True
        assert _is_test_file("tests/foo.py") is True

    def test_detects_test_in_path(self):
        assert _is_test_file("src/tests/foo.py") is True
        assert _is_test_file("tests/unit/test_foo.py") is True

    def test_non_test_file(self):
        assert _is_test_file("calculator.py") is False
        assert _is_test_file("src/utils/helper.py") is False
        assert _is_test_file("__init__.py") is False


# =========================================================================
# Unit tests: _extract_imports_from_file
# =========================================================================


class TestExtractImportsFromFile:
    def test_extracts_standard_imports(self, git_repo):
        imports = _extract_imports_from_file(
            os.path.join(git_repo, "test_calculator.py")
        )
        assert "sys" in imports
        assert "calculator" in imports

    def test_extracts_from_utils(self, git_repo):
        imports = _extract_imports_from_file(
            os.path.join(git_repo, "utils.py")
        )
        assert "math" in imports
        assert "typing" in imports

    def test_nonexistent_file_returns_empty(self):
        assert _extract_imports_from_file("/nonexistent/file.py") == []

    def test_empty_file_returns_empty(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py") as f:
            f.write("# just a comment\n")
            f.flush()
            assert _extract_imports_from_file(f.name) == []


# =========================================================================
# Unit tests: _list_repo_files
# =========================================================================


class TestListRepoFiles:
    def test_git_ls_files_returns_tracked(self, git_repo):
        files = _list_repo_files(git_repo)
        assert len(files) >= 5
        assert "calculator.py" in files
        assert "test_calculator.py" in files
        assert "utils.py" in files

    def test_find_fallback_in_non_git(self, non_git_dir):
        files = _list_repo_files(non_git_dir)
        assert len(files) >= 3
        assert "module_a.py" in files
        assert "module_b.py" in files
        # Non-Python files should still be included
        # (filtering happens at the ranking level)
        assert "data.csv" not in files  # find fallback filters .py only

    def test_empty_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            files = _list_repo_files(tmpdir)
            assert files == []


# =========================================================================
# Integration tests: discover_files
# =========================================================================


class TestDiscoverFiles:
    def test_discovers_from_traceback_in_git_repo(self, git_repo, sample_traceback):
        """Given unknown repo + traceback, discovers correct source file."""
        files = discover_files(
            workspace_path=git_repo,
            traceback_text=sample_traceback,
        )
        assert len(files) >= 1
        assert "calculator.py" in files
        # calculator.py should be ranked first (traceback file)
        assert files[0] == "calculator.py"

    def test_explicit_files_override_discovery(self, git_repo):
        """Explicit source_files path still works (manual fallback)."""
        files = discover_files(
            workspace_path=git_repo,
            traceback_text="",  # No traceback
            explicit_source_files=["utils.py"],
        )
        assert len(files) >= 1
        assert files[0] == "utils.py"

    def test_empty_workspace_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            files = discover_files(workspace_path=tmpdir)
            assert files == []

    def test_ranking_traceback_over_test(self, git_repo, sample_traceback):
        """Traceback files ranked above test files."""
        files = discover_files(
            workspace_path=git_repo,
            traceback_text=sample_traceback,
        )
        # calculator.py should appear before test_calculator.py
        calc_idx = files.index("calculator.py")
        test_idx = files.index("test_calculator.py")
        assert calc_idx < test_idx, (
            f"Expected calculator.py ({calc_idx}) before "
            f"test_calculator.py ({test_idx})"
        )

    def test_empty_traceback_still_finds_files(self, git_repo):
        """Even without traceback, discovers repo files."""
        files = discover_files(workspace_path=git_repo)
        # Should find files via repo scan, maybe with test files first
        assert len(files) >= 1

    def test_imported_module_discovery_from_test(self, git_repo):
        """Test imports of test files should be discoverable."""
        files = discover_files(workspace_path=git_repo)
        # Test file should be in results
        assert "test_calculator.py" in files

    def test_max_discovered_capped(self, git_repo, sample_traceback):
        """Discovery caps at MAX_DISCOVERED_FILES."""
        files = discover_files(
            workspace_path=git_repo,
            traceback_text=sample_traceback,
        )
        assert len(files) <= 8  # MAX_DISCOVERED_FILES


# =========================================================================
# Integration tests: build_context with discovery
# =========================================================================


class TestBuildContextWithDiscovery:
    def test_empty_source_files_triggers_discovery(self, git_repo, sample_traceback):
        """When source_files empty, build_context uses discovery."""
        bug_case = BugCase(
            bug_id="test-001",
            commit_message="fix: handle empty list in process_scores",
            source_files=[],  # Empty — triggers discovery
        )
        ctx = build_context(
            bug_case=bug_case,
            repo_path=git_repo,
            traceback_text=sample_traceback,
        )
        # Should have found files and built context
        assert len(ctx.files) >= 1
        assert "calculator.py" in ctx.files

    def test_explicit_source_files_unchanged(self, git_repo):
        """When source_files specified, no discovery runs."""
        bug_case = BugCase(
            bug_id="test-002",
            commit_message="fix: format output",
            source_files=["formatter.py"],  # Explicit — no discovery
        )
        ctx = build_context(
            bug_case=bug_case,
            repo_path=git_repo,
        )
        assert "formatter.py" in ctx.files
        assert len(ctx.files) == 1  # Only the explicit file

    def test_discovery_respects_parent_commit(self, git_repo):
        """Discovered files are read from parent commit."""
        # Make a change
        with open(os.path.join(git_repo, "calculator.py"), "a") as f:
            f.write("\n# new line\n")
        subprocess.run(
            ["git", "add", "."], cwd=git_repo, capture_output=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "add comment"],
            cwd=git_repo, capture_output=True,
        )

        bug_case = BugCase(
            bug_id="test-003",
            commit_message="initial state",
            source_files=[],  # Discovery should find calculator.py
            parent_commit="HEAD~1",  # Before the change
        )
        ctx = build_context(
            bug_case=bug_case,
            repo_path=git_repo,
            traceback_text='File "calculator.py", line 10',
        )
        assert "calculator.py" in ctx.files
        content = ctx.files["calculator.py"]
        assert "# new line" not in content  # Should be pre-commit version

    def test_no_discovery_no_source_returns_empty(self, git_repo):
        """No discovery result + no source files = empty context."""
        bug_case = BugCase(
            bug_id="test-004",
            commit_message="no files",
            source_files=[],
        )
        ctx = build_context(
            bug_case=bug_case,
            repo_path="/nonexistent/path",
        )
        assert len(ctx.files) == 0

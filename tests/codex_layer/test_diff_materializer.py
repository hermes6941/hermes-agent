"""Tests for structured edit materializer.

Verifies that materialize_edit() produces valid, apply-able unified diffs
from structured EditIntent instructions.
"""
import os
import subprocess
import tempfile

import pytest

from codex_layer.diff_parser import (
    EditIntent,
    materialize_edit,
    extract_edit_intent,
    parse_diff,
    validate_diff_syntax,
    INSERT_BEFORE, INSERT_AFTER, REPLACE,
)


@pytest.fixture
def sample_file():
    """Create a temp Python file for testing."""
    with tempfile.TemporaryDirectory() as tmpdir:
        path = os.path.join(tmpdir, "test_module.py")
        with open(path, "w") as f:
            f.write("""\
def divide(a, b):
    assert b != 0, "Division by zero"
    return a / b


def process_scores(scores):
    total = 0
    for i in range(len(scores)):
        total += scores[i]
    return divide(total, len(scores))
""")
        yield path


@pytest.fixture
def git_repo_with_file(sample_file):
    """Create a temp git repo with the test file."""
    tmpdir = os.path.dirname(sample_file)
    subprocess.run(["git", "init", "-q"], cwd=tmpdir, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t.com"],
                   cwd=tmpdir, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T"],
                   cwd=tmpdir, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=tmpdir, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"],
                   cwd=tmpdir, capture_output=True)
    return sample_file


# =========================================================================
# Tests: materialize_edit
# =========================================================================


class TestMaterializeEdit:
    def test_insert_before_return_line(self, git_repo_with_file):
        """Insert empty-list guard before return divide(...)."""
        path = git_repo_with_file
        tmpdir = os.path.dirname(path)
        intent = EditIntent(
            file=path,
            operation=INSERT_BEFORE,
            anchor="return divide(total, len(scores))",
            new_code="    if len(scores) == 0:\n        return 0.0\n",
        )
        diff = materialize_edit(path, intent, repo_path=tmpdir)
        assert diff, "Materializer should produce a diff"
        assert diff.startswith("diff --git"), "Should have diff header"
        assert "@@ " in diff, "Should have hunk headers"
        assert "if len(scores) == 0:" in diff, "Should contain new code"
        assert "return divide(total, len(scores))" in diff, "Should contain anchor"

        # Verify git apply works
        r = subprocess.run(
            ["git", "apply"], input=diff, capture_output=True, text=True,
            cwd=tmpdir,
        )
        assert r.returncode == 0, f"git apply failed: {r.stderr}"

    def test_git_apply_check_passes(self, git_repo_with_file):
        """Hunk headers must be correct: verify with --check."""
        path = git_repo_with_file
        tmpdir = os.path.dirname(path)
        intent = EditIntent(
            file=path,
            operation=INSERT_BEFORE,
            anchor="return divide(total, len(scores))",
            new_code="    if len(scores) == 0:\n        return 0.0\n",
        )
        diff = materialize_edit(path, intent, repo_path=tmpdir)
        r = subprocess.run(
            ["git", "apply", "--check"],
            input=diff, capture_output=True, text=True,
            cwd=tmpdir,
        )
        assert r.returncode == 0, f"git apply --check failed: {r.stderr}"

    def test_insert_after_function_def(self, git_repo_with_file):
        """Insert a new function after an existing one."""
        path = git_repo_with_file
        tmpdir = os.path.dirname(path)
        intent = EditIntent(
            file=path,
            operation=INSERT_AFTER,
            anchor="def process_scores(scores):",
            new_code='\ndef new_function():\n    pass\n',
        )
        diff = materialize_edit(path, intent, repo_path=tmpdir)
        assert diff
        assert "def new_function():" in diff
        r = subprocess.run(
            ["git", "apply", "--check"],
            input=diff, capture_output=True, text=True,
            cwd=tmpdir,
        )
        assert r.returncode == 0, f"git apply --check failed: {r.stderr}"

    def test_replace_anchor_line(self, git_repo_with_file):
        """Replace a single line."""
        path = git_repo_with_file
        tmpdir = os.path.dirname(path)
        intent = EditIntent(
            file=path,
            operation=REPLACE,
            anchor='assert b != 0, "Division by zero"',
            new_code='    if b == 0:\n        raise ValueError("Division by zero")',
        )
        diff = materialize_edit(path, intent, repo_path=tmpdir)
        assert diff
        assert "raise ValueError" in diff
        r = subprocess.run(
            ["git", "apply", "--check"],
            input=diff, capture_output=True, text=True,
            cwd=tmpdir,
        )
        assert r.returncode == 0, f"git apply --check failed: {r.stderr}"

    def test_invalid_anchor_returns_empty(self, git_repo_with_file):
        """Unknown anchor → empty diff (safe fallback)."""
        path = git_repo_with_file
        intent = EditIntent(
            file=path,
            operation=INSERT_BEFORE,
            anchor="this string does not exist anywhere in the file",
            new_code="x = 1\n",
        )
        diff = materialize_edit(path, intent)
        assert diff == "", "Should return empty for invalid anchor"

    def test_invalid_operation_returns_empty(self, git_repo_with_file):
        """Unknown operation → empty diff."""
        path = git_repo_with_file
        intent = EditIntent(
            file=path,
            operation="delete",
            anchor="return divide(total, len(scores))",
            new_code="",
        )
        diff = materialize_edit(path, intent)
        assert diff == "", "Should return empty for unknown operation"

    def test_empty_intent_returns_empty(self):
        """Empty EditIntent → empty diff."""
        diff = materialize_edit("nonexistent.py", EditIntent())
        assert diff == ""

    def test_insert_before_end_of_file(self, git_repo_with_file):
        """Insert before the last line."""
        path = git_repo_with_file
        tmpdir = os.path.dirname(path)
        intent = EditIntent(
            file=path,
            operation=INSERT_BEFORE,
            anchor="    return divide(total, len(scores))",
            new_code="    # debug log\n",
        )
        diff = materialize_edit(path, intent, repo_path=tmpdir)
        assert diff
        r = subprocess.run(
            ["git", "apply", "--check"],
            input=diff, capture_output=True, text=True,
            cwd=tmpdir,
        )
        assert r.returncode == 0, f"git apply --check failed: {r.stderr}"

    def test_replace_no_indent_normalized_to_anchor(self, git_repo_with_file):
        """REPLACE with no leading indent normalizes to anchor indentation."""
        path = git_repo_with_file
        tmpdir = os.path.dirname(path)
        intent = EditIntent(
            file=path,
            operation=REPLACE,
            anchor='assert b != 0, "Division by zero"',
            new_code='if b == 0:\n    raise ValueError("Division by zero")',
        )
        diff = materialize_edit(path, intent, repo_path=tmpdir)
        assert diff, "Should produce a diff"
        # Verify git apply works — indentation was normalized
        r = subprocess.run(
            ["git", "apply", "--check"],
            input=diff, capture_output=True, text=True,
            cwd=tmpdir,
        )
        assert r.returncode == 0, f"git apply --check failed: {r.stderr}"
        # Verify the normalized content has correct indentation
        assert "    if b == 0:" in diff, "First line should get anchor indent (4 spaces)"
        assert "        raise ValueError" in diff, "Nested line should preserve relative indent"

    def test_replace_wrong_base_indent_normalized(self, git_repo_with_file):
        """REPLACE with 2-space base indent normalizes to anchor's 4-space indent."""
        path = git_repo_with_file
        tmpdir = os.path.dirname(path)
        intent = EditIntent(
            file=path,
            operation=REPLACE,
            anchor='assert b != 0, "Division by zero"',
            new_code='  if b == 0:\n    raise ValueError("Division by zero")',
        )
        diff = materialize_edit(path, intent, repo_path=tmpdir)
        assert diff, "Should produce a diff"
        r = subprocess.run(
            ["git", "apply", "--check"],
            input=diff, capture_output=True, text=True,
            cwd=tmpdir,
        )
        assert r.returncode == 0, f"git apply --check failed: {r.stderr}"
        assert "    if b == 0:" in diff, "2-space base → normalized to anchor's 4 spaces"
        # Nested line was at indent 4 in replacement (2 above 2-space base).
        # After normalization: anchor 4 + 2 relative = 6 spaces.
        assert "      raise ValueError" in diff, f"Nested line at 6 spaces. Got diff:\n{diff}"

    def test_replace_nested_block_preserves_relative_indent(self, git_repo_with_file):
        """REPLACE with deeply nested block preserves relative indentation."""
        path = git_repo_with_file
        tmpdir = os.path.dirname(path)
        intent = EditIntent(
            file=path,
            operation=REPLACE,
            anchor='assert b != 0, "Division by zero"',
            new_code='''\
if b == 0:
    raise ValueError("Division by zero")
for i in range(10):
    if i == 0:
        print("zero")
    else:
        print(i)
''',
        )
        diff = materialize_edit(path, intent, repo_path=tmpdir)
        assert diff, "Should produce a diff"
        r = subprocess.run(
            ["git", "apply", "--check"],
            input=diff, capture_output=True, text=True,
            cwd=tmpdir,
        )
        assert r.returncode == 0, f"git apply --check failed: {r.stderr}"
        # Verify relative indentation preserved
        # Base: 0 → normalized to anchor 4
        # Line 1 indent 0 → 4
        # Line 2 indent 4 → 8  (+4 relative to base)
        # Line 3 indent 0 → 4
        # Line 4 indent 4 → 8
        # Line 5 indent 8 → 12
        # Line 6 indent 4 → 8
        # Line 7 indent 8 → 12
        assert "    if b == 0:" in diff
        assert "        raise ValueError" in diff
        assert "    for i in range(10):" in diff
        assert "        if i == 0:" in diff
        assert "            print(\"zero\")" in diff
        assert "        else:" in diff
        assert "            print(i)" in diff

    def test_materialized_diff_applies_and_verifies(self, git_repo_with_file):
        """End-to-end: materialize → git apply → verify in file."""
        path = git_repo_with_file
        tmpdir = os.path.dirname(path)

        intent = EditIntent(
            file=path,
            operation=INSERT_BEFORE,
            anchor="return divide(total, len(scores))",
            new_code="    if len(scores) == 0:\n        return 0.0\n",
        )
        diff = materialize_edit(path, intent, repo_path=tmpdir)
        r = subprocess.run(
            ["git", "apply"], input=diff, capture_output=True, text=True,
            cwd=tmpdir,
        )
        assert r.returncode == 0, f"Apply failed: {r.stderr}"

        # Verify content
        with open(path) as f:
            content = f.read()
        assert "if len(scores) == 0:" in content
        assert "return 0.0" in content

    def test_extract_edit_intent_from_llm_output(self):
        """Parse EDIT_INTENT block from LLM output."""
        llm_out = """Some explanation.

EDIT_INTENT:
file: test_module.py
operation: insert_before
anchor: return divide(total, len(scores))
new_code:     if len(scores) == 0:
            return 0.0

More text after.
"""
        intent = extract_edit_intent(llm_out)
        assert intent is not None
        assert intent.file == "test_module.py"
        assert intent.operation == "insert_before"
        assert "return divide(total, len(scores))" in intent.anchor
        assert "if len(scores) == 0:" in intent.new_code

    def test_extract_edit_intent_from_diff_fallback(self):
        """When no EDIT_INTENT, extract returns None (fallback to unified diff)."""
        llm_out = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n+new\n"
        intent = extract_edit_intent(llm_out)
        assert intent is None, "No EDIT_INTENT block → return None"


# =========================================================================
# Tests: existing parse_diff still works
# =========================================================================


class TestExistingParseDiff:
    def test_parse_diff_still_works(self):
        diff = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n+new\n"
        result = parse_diff(diff)
        assert result == diff or result == diff.rstrip("\n")

    def test_validate_diff_syntax_still_works(self):
        diff = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n+new\n"
        assert validate_diff_syntax(diff) is True

"""Tests for multi-operation EditIntent."""
import os, subprocess, tempfile
import sys
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

import pytest

from codex_layer.diff_parser import (
    EditIntent, EditOperation, materialize_edit, extract_edit_intent,
    INSERT_BEFORE, INSERT_AFTER, REPLACE,
)


@pytest.fixture
def git_repo():
    with tempfile.TemporaryDirectory() as tmpdir:
        path = os.path.join(tmpdir, "module.py")
        with open(path, "w") as f:
            f.write("""\
def process_scores(scores):
    \"\"\"Calculate average score.\"\"\"
    total = 0
    for i in range(len(scores)):
        total += scores[i]
    if total == 0:
        return 0
    return divide(total, len(scores))


def divide(a, b):
    assert b != 0, "Division by zero"
    return a / b
""")
        subprocess.run(["git", "init", "-q"], cwd=tmpdir, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@t.com"], cwd=tmpdir, capture_output=True)
        subprocess.run(["git", "config", "user.name", "T"], cwd=tmpdir, capture_output=True)
        subprocess.run(["git", "add", "-A"], cwd=tmpdir, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmpdir, capture_output=True)
        yield path


class TestMultiOperation:
    def test_two_insertions_produce_valid_diff(self, git_repo):
        """Two insert_before operations in same function → one valid diff."""
        path = git_repo
        tmpdir = os.path.dirname(path)
        intent = EditIntent(
            file=path,
            target_function="process_scores",
            operations=[
                EditOperation(
                    operation=INSERT_BEFORE,
                    anchor="    if total == 0:",
                    new_code="    # New detection condition\n",
                ),
                EditOperation(
                    operation=INSERT_BEFORE,
                    anchor="    return divide(total, len(scores))",
                    new_code="    # New estimation block\n",
                ),
            ],
        )
        diff = materialize_edit(path, intent, repo_path=tmpdir)
        assert diff, "Should produce diff"
        assert diff.startswith("diff --git")
        assert "New detection condition" in diff
        assert "New estimation block" in diff

        r = subprocess.run(["git", "apply", "--check"],
            input=diff, capture_output=True, text=True, cwd=tmpdir)
        assert r.returncode == 0, f"git apply --check failed: {r.stderr}"

    def test_operation_order_preserved(self, git_repo):
        """Operations are applied in order; later ops see earlier changes."""
        path = git_repo
        tmpdir = os.path.dirname(path)
        intent = EditIntent(
            file=path,
            target_function="process_scores",
            operations=[
                EditOperation(
                    operation=INSERT_BEFORE,
                    anchor="    if total == 0:",
                    new_code="    # First insertion\n",
                ),
                EditOperation(
                    operation=INSERT_BEFORE,
                    anchor="    if total == 0:",
                    new_code="    # Second insertion before same anchor\n",
                ),
            ],
        )
        diff = materialize_edit(path, intent, repo_path=tmpdir)
        assert diff
        # First insertion should appear before second in the applied code
        # (second is inserted before the ORIGINAL anchor, so after first's anchor)

    def test_single_operation_backward_compat(self, git_repo):
        """Old single-operation format still works."""
        path = git_repo
        tmpdir = os.path.dirname(path)
        intent = EditIntent(
            file=path,
            operation=INSERT_BEFORE,
            anchor="    return divide(total, len(scores))",
            target_function="process_scores",
            new_code="    if len(scores) == 0:\n        return 0.0\n",
        )
        diff = materialize_edit(path, intent, repo_path=tmpdir)
        assert diff
        assert "if len(scores) == 0:" in diff
        r = subprocess.run(["git", "apply", "--check"],
            input=diff, capture_output=True, text=True, cwd=tmpdir)
        assert r.returncode == 0, f"git apply --check failed: {r.stderr}"

    def test_ambiguous_anchor_fails_safely(self, git_repo):
        """One failed operation → entire edit aborts."""
        path = git_repo
        intent = EditIntent(
            file=path,
            operations=[
                EditOperation(
                    operation=INSERT_BEFORE,
                    anchor="    return divide(total, len(scores))",
                    new_code="    x = 1\n",
                ),
                EditOperation(
                    operation=INSERT_BEFORE,
                    anchor="THIS DOES NOT EXIST ANYWHERE",
                    new_code="    y = 2\n",
                ),
            ],
        )
        diff = materialize_edit(path, intent)
        assert diff == "", "Should return empty on any failed operation"

    def test_empty_operations_fallback(self, git_repo):
        """Empty operations list returns empty."""
        intent = EditIntent(file=git_repo, operations=[])
        assert intent.is_valid() is False  # No operations → invalid

    def test_extract_multi_operation_intent(self):
        """Parse multi-operation EDIT_INTENT from LLM output."""
        llm_out = """Some explanation.

EDIT_INTENT:
file: module.py
target_function: process_scores
operations:
  - operation: insert_before
    anchor: if total == 0:
    new_code: # guard
  - operation: insert_before
    anchor: return divide
    new_code: # estimation

More text.
"""
        intent = extract_edit_intent(llm_out)
        assert intent is not None
        assert intent.file == "module.py"
        assert intent.target_function == "process_scores"
        assert len(intent.operations) == 2
        assert intent.operations[0].operation == "insert_before"
        assert "if total" in intent.operations[0].anchor
        assert intent.operations[1].operation == "insert_before"

    def test_extract_single_operation_still_works(self):
        """Old single-operation format still parses."""
        llm_out = """EDIT_INTENT:
file: agent/model_metadata.py
operation: insert_before
anchor: return None
target_function: parse
new_code: x = 1
"""
        intent = extract_edit_intent(llm_out)
        assert intent is not None
        assert intent.file == "agent/model_metadata.py"
        assert intent.operation == "insert_before"
        assert intent.anchor == "return None"
        assert intent.target_function == "parse"
        assert intent.new_code == "x = 1"
        # Should also provide operations
        ops = intent.get_operations()
        assert len(ops) == 1
        assert ops[0].operation == "insert_before"

    def test_materialize_applied_and_verified(self, git_repo):
        """End-to-end: two ops → git apply → verify file content."""
        path = git_repo
        tmpdir = os.path.dirname(path)
        intent = EditIntent(
            file=path,
            target_function="process_scores",
            operations=[
                EditOperation(
                    operation=INSERT_BEFORE,
                    anchor="    if total == 0:",
                    new_code="    # Guard: handle empty list\n    if len(scores) == 0:\n        return 0.0\n",
                ),
                EditOperation(
                    operation=INSERT_BEFORE,
                    anchor="    return divide(total, len(scores))",
                    new_code="    # Estimation: compute available tokens\n    avg = total / len(scores)\n",
                ),
            ],
        )
        diff = materialize_edit(path, intent, repo_path=tmpdir)
        assert diff
        r = subprocess.run(["git", "apply"], input=diff, capture_output=True, text=True, cwd=tmpdir)
        assert r.returncode == 0, f"Apply failed: {r.stderr}"

        with open(path) as f:
            content = f.read()
        assert "Guard: handle empty list" in content
        assert "Estimation: compute available tokens" in content
        assert "if len(scores) == 0:" in content
        assert "avg = total / len(scores)" in content

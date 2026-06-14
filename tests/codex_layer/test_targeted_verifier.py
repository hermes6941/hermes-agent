"""Tests for targeted test derivation in BugCase."""
import sys
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

import pytest

from codex_layer.context import BugCase, derive_targeted_test, _test_keyword, _infer_test_files


class TestTestKeyword:
    def test_extracts_keyword_from_commit(self):
        kw = _test_keyword("fix(gateway): return tuple from voice transcription")
        assert kw == "gateway"  # first content word after prefix

    def test_extracts_from_simple_commit(self):
        kw = _test_keyword("fix: handle edge case in process_scores")
        assert kw == "handle"

    def test_empty_commit(self):
        assert _test_keyword("") == ""

    def test_skips_stop_words(self):
        kw = _test_keyword("fix: the a an to in of for on from with by and or overflow")
        assert kw == "overflow"


class TestInferTestFiles:
    def test_converts_source_to_test(self):
        assert _infer_test_files(["agent/model_metadata.py"]) == ["tests/agent/test_model_metadata.py"]

    def test_preserves_existing_test_path(self):
        assert _infer_test_files(["tests/agent/test_foo.py"]) == ["tests/agent/test_foo.py"]

    def test_handles_test_prefix(self):
        assert _infer_test_files(["test_foo.py"]) == ["test_foo.py"]

    def test_empty_input(self):
        assert _infer_test_files([]) == []

    def test_multiple_source_files(self):
        result = _infer_test_files(["agent/foo.py", "agent/bar.py"])
        assert "tests/agent/test_foo.py" in result
        assert "tests/agent/test_bar.py" in result

    def test_handles_nested_path(self):
        assert _infer_test_files(["plugins/langfuse/__init__.py"]) == \
            ["tests/plugins/langfuse/test___init__.py"]

    def test_ignores_non_py_files(self):
        assert _infer_test_files(["agent/model_metadata.py", "README.md"]) == \
            ["tests/agent/test_model_metadata.py"]


class TestDeriveTargetedTest:
    def test_uses_explicit_test_command(self):
        bc = BugCase(bug_id="t", commit_message="fix: overflow",
                     test_command="python3 -m pytest tests/agent/test_foo.py -q")
        assert derive_targeted_test(bc) == bc.test_command

    def test_uses_failing_test_with_file(self):
        bc = BugCase(bug_id="t", commit_message="fix: char-based overflow",
                     failing_test="tests/agent/test_model_metadata.py")
        cmd = derive_targeted_test(bc)
        assert cmd is not None
        assert "tests/agent/test_model_metadata.py" in cmd
        assert "-k" in cmd  # keyword extracted from commit

    def test_infers_from_source_files(self):
        bc = BugCase(bug_id="t", commit_message="fix: recover from char-based overflow",
                     source_files=["agent/model_metadata.py"])
        cmd = derive_targeted_test(bc)
        assert cmd is not None
        assert "tests/agent/test_model_metadata.py" in cmd

    def test_returns_none_when_no_target(self):
        bc = BugCase(bug_id="t", commit_message="fix: overflow")
        assert derive_targeted_test(bc) is None

    def test_failing_test_with_node_id(self):
        bc = BugCase(bug_id="t", commit_message="fix: overflow",
                     failing_test="tests/agent/test_foo.py::test_bar")
        cmd = derive_targeted_test(bc)
        assert cmd is not None
        assert "::test_bar" in cmd
        # No -k when full node_id is provided
        assert "-k" not in cmd

    def test_multiple_source_files(self):
        bc = BugCase(bug_id="t", commit_message="fix: misclassify errors",
                     source_files=["agent/error_classifier.py", "scripts/release.py"])
        cmd = derive_targeted_test(bc)
        assert cmd is not None
        assert "tests/agent/test_error_classifier.py" in cmd

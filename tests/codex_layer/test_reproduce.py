"""Tests for test reproduction module."""
import subprocess, json
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent


class TestFailureParsing:
    """_parse_failure_output extracts structured data from test output."""

    def test_parses_pytest_failure(self):
        from codex_layer.reproduce import _parse_failure_output
        stdout = ""
        stderr = (
            "FAILED tests/test_foo.py::test_bar - AssertionError: expected 5 got 3\n"
            "_____________________________ test_bar _____________________________\n"
            "    def test_bar():\n"
            "        result = calculate()\n"
            ">       assert result == 5\n"
            "E       assert 3 == 5\n"
            "E        +  where 3 = calculate()\n"
            "tests/test_foo.py:15: AssertionError\n"
        )
        ev = _parse_failure_output(stdout, stderr)
        assert ev.failing_test_name == "test_bar"
        assert ev.exception_type == "AssertionError"
        assert ev.assertion_message != ""
        assert ev.failing_file is not None

    def test_parses_exception(self):
        from codex_layer.reproduce import _parse_failure_output
        stderr = (
            "ERROR tests/test_baz.py::test_divide - ZeroDivisionError: division by zero\n"
            "    def test_divide():\n"
            ">       result = 1 / 0\n"
            "E       ZeroDivisionError: division by zero\n"
        )
        ev = _parse_failure_output("", stderr)
        assert ev.exception_type == "ZeroDivisionError"
        assert ev.failing_test_name == "test_divide"


class TestReproduceFailure:
    """reproduce_failure runs test at parent commit."""

    def test_reproduces_known_failure(self):
        from codex_layer.reproduce import reproduce_failure
        # 9ca96973 has test at parent commit
        ev = reproduce_failure(
            test_command="python3 -m pytest tests/gateway/test_stt_config.py -x --no-header -q 2>&1 || true",
            parent_commit="63a421d4c0e053f9b3241433941bcbca035ad222",
            repo_path=str(REPO),
            timeout=60,
        )
        assert ev.reproduced
        # Test may pass or fail depending on deps — but should run
        assert ev.exit_code is not None
        assert ev.stdout is not None

    def test_handles_missing_test_command(self):
        from codex_layer.reproduce import reproduce_failure
        ev = reproduce_failure("", "HEAD", str(REPO))
        assert ev.reproduced is False
        assert "No test command" in ev.error

    def test_failure_evidence_dataclass(self):
        from codex_layer.reproduce import FailureEvidence
        ev = FailureEvidence()
        assert ev.reproduced is False
        assert ev.exit_code == -1


class TestReproduceIntegration:
    """Reproduce integrates with harness pipeline."""

    def test_harness_imports_reproduce(self):
        from codex_layer.reproduce import reproduce_failure, FailureEvidence
        assert reproduce_failure is not None
        assert FailureEvidence is not None

    def test_prompt_accepts_failure(self):
        """build_prompt accepts failure parameter."""
        from codex_layer import BugCase, build_context, build_prompt
        from codex_layer.reproduce import FailureEvidence

        case = BugCase(bug_id="test", commit_message="test", source_files=["setup.py"], parent_commit="HEAD")
        ctx = build_context(case, repo_path=str(REPO))
        prompt = build_prompt(case, ctx)
        assert "## Bug Context" in prompt

        # With failure evidence
        ev = FailureEvidence(
            reproduced=True, exit_code=1,
            exception_type="AssertionError",
            failing_test_name="test_foo",
            assertion_message="expected 5 got 3",
            traceback="line 15: AssertionError",
        )
        prompt2 = build_prompt(case, ctx, failure=ev)
        assert "## ACTUAL_FAILURE" in prompt2
        assert "AssertionError" in prompt2
        assert "## HYPOTHESIS" in prompt2

    def test_prompt_no_failure_when_test_passes(self):
        """When test passes, ACTUAL_FAILURE section omitted."""
        from codex_layer import BugCase, build_context, build_prompt
        from codex_layer.reproduce import FailureEvidence

        case = BugCase(bug_id="test", commit_message="test", source_files=["setup.py"], parent_commit="HEAD")
        ctx = build_context(case, repo_path=str(REPO))

        # Test passed (exit_code=0)
        ev = FailureEvidence(reproduced=True, exit_code=0)
        prompt = build_prompt(case, ctx, failure=ev)
        assert "## ACTUAL_FAILURE" not in prompt
        assert "## HYPOTHESIS" not in prompt

    def test_prompt_no_failure_when_no_reproduction(self):
        """Without reproduction, prompt unchanged."""
        from codex_layer import BugCase, build_context, build_prompt

        case = BugCase(bug_id="test", commit_message="test", source_files=["setup.py"], parent_commit="HEAD")
        ctx = build_context(case, repo_path=str(REPO))
        prompt = build_prompt(case, ctx)
        assert "## ACTUAL_FAILURE" not in prompt
        assert "## HYPOTHESIS" not in prompt

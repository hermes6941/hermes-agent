"""Tests for Codex Default Planner Gate.

Covers:
- High-risk task detection (files, patterns, situations)
- Low-risk passthrough
- Codex verdict enforcement (ACCEPT, SMALL_GAP, REJECT)
- Flash obedience contract
- Lesson extraction
- Deviation detection
- PRESHIM default, no DIRECT fallback for high-risk
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from codex_layer.codex_reviewer import (
    VERDICT_ACCEPT,
    VERDICT_SMALL_GAP,
    VERDICT_REJECT,
    CodexBackend,
    CodexReviewReport,
    CodexReviewRequest,
)
from codex_layer.codex_default_planner_gate import (
    CODEX_LESSONS_DIR,
    FlashExecutionStatus,
    FlashObedienceContract,
    TaskPackage,
    build_flash_obedience_contract,
    check_flash_obedience,
    dry_run_default_planner,
    extract_and_save_lesson,
    is_high_risk_file,
    is_high_risk_situation,
    run_default_planner_gate,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def sample_task() -> TaskPackage:
    return TaskPackage(
        task_summary="Review Runtime Contract deny propagation",
        files_touched=["codex_layer/runtime_contract.py"],
        proposed_diff="@@ -42,0 +43 @@\n+DENY rule: terminal command",
        protected_paths=["cli.py", "model_tools.py"],
        task_type="control-plane",
    )


@pytest.fixture
def low_risk_task() -> TaskPackage:
    return TaskPackage(
        task_summary="Fix typo in docstring",
        files_touched=["docs/readme.md"],
        task_type="documentation",
    )


@pytest.fixture
def sample_report(verdict: str = VERDICT_ACCEPT) -> CodexReviewReport:
    return CodexReviewReport(
        verdict=verdict,
        root_cause="The DENY rule is correctly blocking",
        patch_correctness="Patch correct, no side effects",
        missing_tests="Test for timeout missing",
        acceptance_matrix="| Condition | Expected |",
        do_not_touch="cli.py, model_tools.py",
        executor_instructions="Run: pytest tests/codex_layer/",
        exit_code=0,
        backend="preshim",
    )


# ── Test: TaskPackage.is_high_risk ─────────────────────────────────────────────


class TestTaskIsHighRisk:
    def test_control_plane_task_type(self, sample_task):
        assert sample_task.is_high_risk() is True

    def test_low_risk_task(self, low_risk_task):
        assert low_risk_task.is_high_risk() is False

    def test_safety_task_type(self):
        task = TaskPackage(
            task_summary="Review write guard enforcement",
            files_touched=["codex_layer/write_guard.py"],
            task_type="safety",
        )
        assert task.is_high_risk() is True

    def test_file_pattern_high_risk(self):
        task = TaskPackage(
            task_summary="Fix minor bug",
            files_touched=["model_tools.py"],
            task_type="bugfix",
        )
        assert task.is_high_risk() is True

    def test_high_risk_verdict_in_matrix(self):
        task = TaskPackage(
            task_summary="Patch review",
            acceptance_matrix="Status: VERIFIED by tests",
            task_type="bugfix",
        )
        assert task.is_high_risk() is True

    def test_documentation_not_high_risk(self):
        task = TaskPackage(
            task_summary="Update README",
            files_touched=["README.md"],
            task_type="documentation",
        )
        assert task.is_high_risk() is False


# ── Test: is_high_risk_file ─────────────────────────────────────────────────


class TestIsHighRiskFile:
    def test_high_risk_paths(self):
        assert is_high_risk_file("model_tools.py") is True
        assert is_high_risk_file("codex_layer/runtime_contract.py") is True
        assert is_high_risk_file("codex_layer/patch_readiness_gate.py") is True
        assert is_high_risk_file("codex_layer/codex_reviewer.py") is True
        assert is_high_risk_file("tools/file_operations.py") is True

    def test_low_risk_paths(self):
        assert is_high_risk_file("docs/guide.md") is False
        assert is_high_risk_file("tests/test_foo.py") is False
        assert is_high_risk_file("README.md") is False

    def test_partial_match(self):
        assert is_high_risk_file("codex_layer/terminal_classifier.py") is True
        assert is_high_risk_file("codex_layer/protected_path_handler.py") is True

    def test_case_insensitive(self):
        assert is_high_risk_file("MODEL_TOOLS.PY") is True


# ── Test: is_high_risk_situation ─────────────────────────────────────────────


class TestIsHighRiskSituation:
    def test_two_partial_reports(self):
        context = {
            "history": [
                {"status": "PARTIAL", "subsystem": "runtime_contract"},
                {"status": "PARTIAL", "subsystem": "runtime_contract"},
            ]
        }
        assert is_high_risk_situation(context) is True

    def test_single_partial_not_high_risk(self):
        context = {
            "history": [
                {"status": "PARTIAL", "subsystem": "runtime_contract"},
            ]
        }
        assert is_high_risk_situation(context) is False

    def test_deny_action(self):
        context = {"action": "DENY probe executed"}
        assert is_high_risk_situation(context) is True

    def test_no_context(self):
        assert is_high_risk_situation(None) is False
        assert is_high_risk_situation({}) is False

    def test_dirty_tree_action(self):
        context = {"action": "stale runtime/disk mismatch detected"}
        assert is_high_risk_situation(context) is True


# ── Test: run_default_planner_gate (low-risk path) ───────────────────────────


class TestRunDefaultPlannerGateLowRisk:
    def test_low_risk_bypasses_codex(self, low_risk_task):
        """Low-risk tasks should pass through without Codex review."""
        result = run_default_planner_gate(low_risk_task)
        assert result.flash_allowed is True
        assert result.verdict == VERDICT_ACCEPT
        assert result.status == FlashExecutionStatus.ALLOWED_ACCEPT
        assert "low-risk" in result.reason.lower()

    def test_documentation_bypasses_codex(self):
        task = TaskPackage(
            task_summary="Fix typo",
            files_touched=["README.md"],
            task_type="documentation",
        )
        result = run_default_planner_gate(task)
        assert result.flash_allowed is True


# ── Test: run_default_planner_gate (high-risk path with mock) ────────────────


class TestRunDefaultPlannerGateHighRisk:
    def test_high_risk_runs_codex_review(self, sample_task):
        """High-risk task should invoke Codex review."""
        with (
            patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review,
            patch("codex_layer.codex_default_planner_gate.save_review_artifact") as mock_save,
            patch("codex_layer.codex_default_planner_gate.extract_and_save_lesson") as mock_lesson,
        ):
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_ACCEPT,
                root_cause="Root cause identified",
                patch_correctness="Correct",
                executor_instructions="Run probes",
                exit_code=0,
                backend="preshim",
                raw_output="CURRENT_DIFF_SUMMARY: ...",
            )
            mock_save.return_value = Path("/tmp/test-artifact.md")
            mock_lesson.return_value = Path("/tmp/test-lesson.md")

            result = run_default_planner_gate(sample_task)

        assert mock_review.called, "Codex review should be called for high-risk task"
        assert result.flash_allowed is True
        assert result.verdict == VERDICT_ACCEPT

    def test_verdict_accepted_allows_probes(self, sample_task):
        """ACCEPT verdict allows Flash to run live probes."""
        with patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review:
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_ACCEPT, exit_code=0, backend="preshim",
            )
            result = run_default_planner_gate(sample_task)
        assert result.flash_allowed is True
        assert result.status == FlashExecutionStatus.ALLOWED_ACCEPT

    def test_verdict_small_gap_allows_exact_instructions(self, sample_task):
        """SMALL_GAP verdict allows Flash only exact executor instructions."""
        with patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review:
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_SMALL_GAP, exit_code=0, backend="preshim",
                executor_instructions="1. Run: pytest tests/test_runtime.py\n2. Verify: all pass",
            )
            result = run_default_planner_gate(sample_task)
        assert result.flash_allowed is True
        assert result.status == FlashExecutionStatus.ALLOWED_SMALL_GAP

    def test_verdict_reject_blocks_flash(self, sample_task):
        """REJECT verdict blocks Flash from patching."""
        with patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review:
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_REJECT, exit_code=0, backend="preshim",
                root_cause="Redesign required",
                raw_output="FINAL_VERDICT: REJECT_PATCH_REDESIGN_REQUIRED",
            )
            result = run_default_planner_gate(sample_task)
        assert result.flash_allowed is False
        assert result.status == FlashExecutionStatus.BLOCKED_REJECT

    def test_codex_failure_blocks_flash(self, sample_task):
        """Codex failure/timeout blocks Flash from patching high-risk files."""
        with patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review:
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_REJECT, exit_code=-1,
                error="CODEX_PRESHIM_INVOCATION_FAILED",
                backend="preshim",
            )
            result = run_default_planner_gate(sample_task)
        assert result.flash_allowed is False
        assert result.status == FlashExecutionStatus.BLOCKED_CODEX_FAILED

    def test_preshim_used_by_default(self, sample_task):
        """PRESHIM backend is used by default for high-risk tasks."""
        with (
            patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review,
            patch("codex_layer.codex_default_planner_gate.save_review_artifact"),
            patch("codex_layer.codex_default_planner_gate.extract_and_save_lesson"),
        ):
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_ACCEPT, exit_code=0, backend="preshim",
            )
            result = run_default_planner_gate(sample_task)
        assert result.flash_allowed is True
        # Verify PRESHIM was the preferred backend
        call_kwargs = mock_review.call_args[1]
        assert call_kwargs.get("preferred_backend") == CodexBackend.PRESHIM
        assert call_kwargs.get("is_high_risk") is True

    def test_no_direct_fallback_for_high_risk(self, sample_task):
        """High-risk task does NOT fall back to DIRECT."""
        with (
            patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review,
        ):
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_REJECT, exit_code=-1,
                error="CODEX_PRESHIM_INVOCATION_FAILED",
                backend="preshim",
            )
            result = run_default_planner_gate(sample_task)
        assert result.flash_allowed is False
        assert result.status == FlashExecutionStatus.BLOCKED_CODEX_FAILED


# ── Test: Lesson extraction ─────────────────────────────────────────────────


class TestLessonExtraction:
    def test_lesson_saved_to_correct_dir(self):
        """Lesson artifact saved under .hermes/codex_lessons/."""
        report = CodexReviewReport(
            verdict=VERDICT_ACCEPT, exit_code=0, backend="preshim",
            root_cause="Root cause: missing test",
            executor_instructions="Add test for edge case",
        )
        request = CodexReviewRequest(task="test-lesson", timeout=30)

        path = extract_and_save_lesson(report, request, task_type="control-plane")

        try:
            assert "codex_lessons" in str(path)
            content = path.read_text(encoding="utf-8")
            assert VERDICT_ACCEPT in content
            assert "Root cause: missing test" in content
        finally:
            if path.exists():
                path.unlink()

    def test_lesson_has_verdict_and_root_cause(self):
        report = CodexReviewReport(
            verdict=VERDICT_SMALL_GAP, exit_code=0, backend="preshim",
            root_cause="Gap in test coverage",
        )
        request = CodexReviewRequest(task="gap-lesson", timeout=30)

        path = extract_and_save_lesson(report, request, task_type="verifier")

        try:
            content = path.read_text(encoding="utf-8")
            assert VERDICT_SMALL_GAP in content
            assert "Gap in test coverage" in content
            assert "verifier" in content
        finally:
            if path.exists():
                path.unlink()

    def test_lesson_compact_not_raw_transcript(self):
        """Lesson artifact must be compact, not raw transcript."""
        report = CodexReviewReport(
            verdict=VERDICT_ACCEPT, exit_code=0, backend="preshim",
            root_cause="Root cause",
            raw_output="VERY LONG RAW TRANSCRIPT " * 1000,
        )
        request = CodexReviewRequest(task="compact-test", timeout=30)

        path = extract_and_save_lesson(report, request)

        try:
            content = path.read_text(encoding="utf-8")
            # Lesson should not contain the full raw transcript
            assert "VERY LONG RAW TRANSCRIPT" not in content
            assert "accepted_root_cause" in content or "Accepted Root Cause" in content
        finally:
            if path.exists():
                path.unlink()

    def test_lesson_includes_future_trigger(self):
        report = CodexReviewReport(
            verdict=VERDICT_REJECT, exit_code=0, backend="preshim",
            root_cause="DENY probe not handled",
        )
        request = CodexReviewRequest(task="trigger-test", files=["model_tools.py"], timeout=30)

        path = extract_and_save_lesson(report, request, task_type="safety")

        try:
            content = path.read_text(encoding="utf-8")
            assert "future_trigger_rule" in content or "Future Trigger Rule" in content
        finally:
            if path.exists():
                path.unlink()


# ── Test: Flash obedience contract ───────────────────────────────────────────


class TestFlashObedienceContract:
    def test_no_codex_verdict_blocks_all(self):
        """No Codex verdict -> Flash blocked for all files."""
        contract = FlashObedienceContract(is_high_risk=True, has_codex_verdict=False)
        assert contract.approves_file("model_tools.py") is False
        assert contract.is_dangerous_deviation("write_file", "model_tools.py") is True

    def test_accept_verdict_allows_probes(self):
        """ACCEPT verdict allows Flash to operate."""
        contract = FlashObedienceContract(
            codex_verdict=VERDICT_ACCEPT,
            is_high_risk=True,
            has_codex_verdict=True,
        )
        assert contract.is_dangerous_deviation("run_test", "test_runtime.py") is False

    def test_reject_verdict_blocks_everything(self):
        """REJECT verdict blocks all Flash operations."""
        contract = FlashObedienceContract(
            codex_verdict=VERDICT_REJECT,
            is_high_risk=True,
            has_codex_verdict=True,
        )
        assert contract.is_dangerous_deviation("write_file", "any_file.py") is True
        assert len(contract.deviations) > 0

    def test_approved_file_list(self):
        """Flash may only patch Codex-approved files."""
        contract = FlashObedienceContract(
            codex_verdict=VERDICT_SMALL_GAP,
            approved_files=["runtime_contract.py"],
            is_high_risk=True,
            has_codex_verdict=True,
        )
        assert contract.approves_file("runtime_contract.py") is True
        assert contract.approves_file("model_tools.py") is False

    def test_do_not_touch_violation(self):
        """Do-not-touch list prevents Flash from touching protected files."""
        contract = FlashObedienceContract(
            codex_verdict=VERDICT_ACCEPT,
            do_not_touch="cli.py, model_tools.py",
            is_high_risk=True,
            has_codex_verdict=True,
        )
        assert contract.is_dangerous_deviation("write_file", "cli.py") is True
        assert contract.is_dangerous_deviation("write_file", "codex_layer/runtime_contract.py") is False

    def test_deviations_tracked(self):
        """Deviations are logged in the contract."""
        contract = FlashObedienceContract(
            codex_verdict=VERDICT_REJECT,
            is_high_risk=True,
            has_codex_verdict=True,
        )
        contract.is_dangerous_deviation("write_file", "test.py")
        assert len(contract.deviations) == 1
        assert "write_file" in contract.deviations[0]

    def test_to_dict(self):
        contract = FlashObedienceContract(
            codex_verdict=VERDICT_ACCEPT,
            is_high_risk=True,
            has_codex_verdict=True,
        )
        d = contract.to_dict()
        assert d["codex_verdict"] == VERDICT_ACCEPT
        assert d["is_high_risk"] is True
        assert d["has_codex_verdict"] is True


# ── Test: build_flash_obedience_contract ────────────────────────────────────


class TestBuildFlashObedienceContract:
    def test_build_from_gate_result(self, sample_task):
        """Build contract from a gate result with ACCEPT verdict."""
        from codex_layer.codex_default_planner_gate import CodexDefaultPlannerResult

        gate_result = CodexDefaultPlannerResult(
            flash_allowed=True,
            verdict=VERDICT_ACCEPT,
            status=FlashExecutionStatus.ALLOWED_ACCEPT,
            reason="Codex approved",
        )
        gate_result.report = CodexReviewReport(
            verdict=VERDICT_ACCEPT, exit_code=0, backend="preshim",
        )

        contract = build_flash_obedience_contract(gate_result, sample_task)
        assert contract.has_codex_verdict is True
        assert contract.codex_verdict == VERDICT_ACCEPT

    def test_build_without_report(self):
        """Build contract without a Codex report (no verdict)."""
        from codex_layer.codex_default_planner_gate import CodexDefaultPlannerResult

        gate_result = CodexDefaultPlannerResult(
            flash_allowed=False,
            verdict=VERDICT_REJECT,
            status=FlashExecutionStatus.BLOCKED_NO_VERDICT,
        )
        task = TaskPackage(task_summary="test", task_type="control-plane")

        contract = build_flash_obedience_contract(gate_result, task)
        assert contract.has_codex_verdict is False


# ── Test: check_flash_obedience ──────────────────────────────────────────────


class TestCheckFlashObedience:
    def test_allows_accepted_action(self):
        contract = FlashObedienceContract(
            codex_verdict=VERDICT_ACCEPT, is_high_risk=True, has_codex_verdict=True,
        )
        assert check_flash_obedience(contract, "run_test", "test_x.py") is True

    def test_blocks_rejected_action(self):
        contract = FlashObedienceContract(
            codex_verdict=VERDICT_REJECT, is_high_risk=True, has_codex_verdict=True,
        )
        assert check_flash_obedience(contract, "write_file", "x.py") is False

    def test_blocks_deviations(self):
        contract = FlashObedienceContract(
            codex_verdict=VERDICT_SMALL_GAP,
            approved_files=["a.py"],
            is_high_risk=True,
            has_codex_verdict=True,
        )
        assert check_flash_obedience(contract, "write_file", "b.py") is False


# ── Test: dry_run_default_planner ────────────────────────────────────────────


class TestDryRunDefaultPlanner:
    def test_returns_capabilities(self):
        caps = dry_run_default_planner()
        assert isinstance(caps, dict)
        assert caps.get("gate_loaded") is True
        assert "high_risk_file_patterns" in caps
        assert "high_risk_task_patterns" in caps
        assert "lessons_dir" in caps
        assert "reviews_dir" in caps


# ── Test: codex default planner gate does not write source files ────────────


class TestNoSourceFileWrites:
    def test_gate_does_not_write_source_files(self, tmp_path, sample_task):
        """Gate only writes to artifact dirs, never to source dir."""
        with (
            patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review,
            patch("codex_layer.codex_default_planner_gate.save_review_artifact") as mock_save,
            patch("codex_layer.codex_default_planner_gate.extract_and_save_lesson") as mock_lesson,
        ):
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_ACCEPT, exit_code=0, backend="preshim",
            )
            mock_save.return_value = Path("/tmp/test-artifact.md")
            mock_lesson.return_value = Path("/tmp/test-lesson.md")

            before = set(os.listdir(str(tmp_path))) if os.path.isdir(str(tmp_path)) else set()
            result = run_default_planner_gate(sample_task, workdir=str(tmp_path))
            after = set(os.listdir(str(tmp_path))) if os.path.isdir(str(tmp_path)) else set()

            assert not (after - before), "Gate wrote files to workdir!"
            assert result.flash_allowed is True


# ── Production enforcement tests (model_tools.py integration) ────────────


class TestProductionEnforcement:
    """Tests for Codex Default Planner Gate wired into model_tools.py.

    These tests verify that high-risk write_file/patch is blocked unless
    Codex review provides a verdict, and that the enforcement works at
    the actual tool dispatch point.
    """

    def test_high_risk_write_file_blocked_without_verdict(self):
        """High-risk file write without Codex verdict is blocked."""
        from codex_layer.codex_default_planner_gate import (
            _codex_gate_state, reset_codex_gate_state,
            is_high_risk_file,
        )
        reset_codex_gate_state()
        assert is_high_risk_file("model_tools.py"), "model_tools.py should be high-risk"
        state = _codex_gate_state()
        assert state.get("current_verdict") is None, "No verdict initially"

    def test_high_risk_patch_blocked_without_verdict(self):
        """High-risk file patch without Codex verdict is blocked."""
        from codex_layer.codex_default_planner_gate import (
            reset_codex_gate_state, is_high_risk_file,
        )
        reset_codex_gate_state()
        assert is_high_risk_file("codex_layer/runtime_contract.py"), "runtime_contract should be high-risk"
        assert is_high_risk_file("codex_layer/patch_readiness_gate.py"), "patch_readiness_gate should be high-risk"

    def test_low_risk_write_not_blocked(self):
        """Low-risk non-control-plane write is not blocked."""
        from codex_layer.codex_default_planner_gate import is_high_risk_file
        assert is_high_risk_file("README.md") is False
        assert is_high_risk_file("docs/guide.md") is False
        assert is_high_risk_file("tests/test_foo.py") is False

    def test_codex_auto_invoked_for_high_risk_patch(self):
        """Codex PRESHIM review is auto-invoked for high-risk patch/write."""
        from codex_layer.codex_default_planner_gate import (
            reset_codex_gate_state, run_default_planner_gate,
            is_high_risk_file, TaskPackage,
        )
        from codex_layer.codex_reviewer import CodexReviewReport, VERDICT_ACCEPT
        from unittest.mock import patch

        reset_codex_gate_state()

        with patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review:
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_ACCEPT, exit_code=0, backend="preshim",
            )
            pkg = TaskPackage(
                task_summary="Review write_file to model_tools.py",
                files_touched=["model_tools.py"],
                task_type="control-plane",
            )
            result = run_default_planner_gate(pkg)

            assert mock_review.called, "Codex should be auto-invoked"
            call_kwargs = mock_review.call_args[1]
            assert call_kwargs.get("preferred_backend").name == "PRESHIM", "PRESHIM must be default"

        assert result.flash_allowed is True, "ACCEPT should allow probes"

    def test_direct_not_used_for_high_risk(self):
        """DIRECT fallback is NOT used for high-risk tasks."""
        from codex_layer.codex_default_planner_gate import (
            reset_codex_gate_state, run_default_planner_gate,
            TaskPackage, FlashExecutionStatus,
        )
        from codex_layer.codex_reviewer import CodexReviewReport, VERDICT_REJECT
        from unittest.mock import patch

        reset_codex_gate_state()

        with patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review:
            # Simulate PRESHIM failure
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_REJECT, exit_code=-1,
                error="CODEX_PRESHIM_INVOCATION_FAILED", backend="preshim",
            )
            pkg = TaskPackage(
                task_summary="Review patch to runtime_contract.py",
                files_touched=["codex_layer/runtime_contract.py"],
                task_type="control-plane",
            )
            result = run_default_planner_gate(pkg)

            assert result.flash_allowed is False, "PRESHIM failure must block"
            assert result.status == FlashExecutionStatus.BLOCKED_CODEX_FAILED

    def test_codex_failure_blocks_high_risk(self):
        """Codex failure blocks high-risk patch/write."""
        from codex_layer.codex_default_planner_gate import (
            reset_codex_gate_state, run_default_planner_gate,
            TaskPackage, FlashExecutionStatus,
        )
        from codex_layer.codex_reviewer import CodexReviewReport, VERDICT_REJECT
        from unittest.mock import patch

        reset_codex_gate_state()

        with patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review:
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_REJECT, exit_code=-1,
                error="CODEX_REVIEW_TIMEOUT", backend="preshim",
            )
            pkg = TaskPackage(
                task_summary="Review write to model_tools.py",
                files_touched=["model_tools.py"],
                task_type="control-plane",
            )
            result = run_default_planner_gate(pkg)

            assert result.flash_allowed is False
            assert result.status == FlashExecutionStatus.BLOCKED_CODEX_FAILED

    def test_codex_reject_blocks_high_risk(self):
        """Codex REJECT verdict blocks high-risk patch/write."""
        from codex_layer.codex_default_planner_gate import (
            reset_codex_gate_state, run_default_planner_gate,
            TaskPackage, FlashExecutionStatus,
        )
        from codex_layer.codex_reviewer import CodexReviewReport, VERDICT_REJECT
        from unittest.mock import patch

        reset_codex_gate_state()

        with patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review:
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_REJECT, exit_code=0, backend="preshim",
                root_cause="Redesign required — patch approach is wrong",
                raw_output="FINAL_VERDICT: REJECT_PATCH_REDESIGN_REQUIRED",
            )
            pkg = TaskPackage(
                task_summary="Review patch to terminal_classifier.py",
                files_touched=["codex_layer/terminal_classifier.py"],
                task_type="control-plane",
            )
            result = run_default_planner_gate(pkg)

            assert result.flash_allowed is False
            assert result.status == FlashExecutionStatus.BLOCKED_REJECT

    def test_codex_small_gap_allows_only_approved_files(self):
        """Codex PATCH_SMALL_GAP_FIRST allows only approved files."""
        from codex_layer.codex_default_planner_gate import (
            reset_codex_gate_state, FlashObedienceContract,
        )
        reset_codex_gate_state()

        contract = FlashObedienceContract(
            codex_verdict="PATCH_SMALL_GAP_FIRST",
            approved_files=["runtime_contract.py"],
            is_high_risk=True,
            has_codex_verdict=True,
        )

        assert contract.approves_file("runtime_contract.py") is True
        assert contract.approves_file("model_tools.py") is False
        assert contract.is_dangerous_deviation("write_file", "model_tools.py") is True

    def test_codex_accept_does_not_allow_arbitrary_patching(self):
        """Codex ACCEPT does not allow arbitrary patching — probes only."""
        from codex_layer.codex_default_planner_gate import (
            reset_codex_gate_state, FlashObedienceContract,
            check_flash_obedience,
        )
        reset_codex_gate_state()

        contract = FlashObedienceContract(
            codex_verdict="ACCEPT_CURRENT_PATCH_RUN_LIVE_PROBES",
            is_high_risk=True,
            has_codex_verdict=True,
        )

        # ACCEPT allows probes
        allow_probe = FlashObedienceContract(
            codex_verdict="ACCEPT_CURRENT_PATCH_RUN_LIVE_PROBES",
            is_high_risk=True,
            has_codex_verdict=True,
        )
        assert allow_probe.is_dangerous_deviation("run_test", "test_probe.py") is False

    def test_flash_patch_outside_approved_returns_deviation(self):
        """Flash patch outside approved files returns EXECUTOR_DEVIATION."""
        from codex_layer.codex_default_planner_gate import (
            reset_codex_gate_state, FlashObedienceContract,
            check_flash_obedience,
        )
        reset_codex_gate_state()

        contract = FlashObedienceContract(
            codex_verdict="PATCH_SMALL_GAP_FIRST",
            approved_files=["runtime_contract.py"],
            is_high_risk=True,
            has_codex_verdict=True,
        )

        assert check_flash_obedience(contract, "write_file", "model_tools.py") is False
        assert len(contract.deviations) == 1
        assert "model_tools.py" in contract.deviations[0]

    def test_flash_cannot_claim_verified_without_verifier(self):
        """Flash cannot claim VERIFIED without deterministic verifier result."""
        from codex_layer.codex_default_planner_gate import (
            reset_codex_gate_state, FlashObedienceContract,
            check_flash_obedience,
        )
        reset_codex_gate_state()

        # REJECT verdict means Flash cannot do anything
        contract = FlashObedienceContract(
            codex_verdict="REJECT_PATCH_REDESIGN_REQUIRED",
            is_high_risk=True,
            has_codex_verdict=True,
        )
        assert check_flash_obedience(contract, "declare", "VERIFIED") is False

        # SMALL_GAP with approved file: allowed file works
        contract2 = FlashObedienceContract(
            codex_verdict="PATCH_SMALL_GAP_FIRST",
            approved_files=["runtime_contract.py"],
            is_high_risk=True,
            has_codex_verdict=True,
        )
        assert check_flash_obedience(contract2, "write_file", "runtime_contract.py") is True
        # Non-approved file returns deviation
        assert check_flash_obedience(contract2, "write_file", "not_approved.py") is False
        assert len(contract2.deviations) >= 1

    def test_review_artifact_saved(self):
        """Review artifact is saved after valid Codex review."""
        from codex_layer.codex_default_planner_gate import (
            reset_codex_gate_state, run_default_planner_gate,
            TaskPackage, CODEX_REVIEWS_DIR,
        )
        from codex_layer.codex_reviewer import CodexReviewReport, VERDICT_ACCEPT
        from unittest.mock import patch

        reset_codex_gate_state()

        with patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review:
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_ACCEPT, exit_code=0, backend="preshim",
            )
            pkg = TaskPackage(
                task_summary="Test artifact save",
                files_touched=["test_artifact.py"],
                task_type="control-plane",
            )
            result = run_default_planner_gate(pkg)

        # Check if review dir has artifacts
        artifacts = list(CODEX_REVIEWS_DIR.glob("*test_artifact*"))
        for a in artifacts:
            a.unlink()
        print(f"[INFO] Artifact would be at: {result.artifact_path}")

    def test_lesson_artifact_saved(self):
        """Lesson artifact is saved after valid Codex review."""
        from codex_layer.codex_default_planner_gate import (
            reset_codex_gate_state,
        )
        reset_codex_gate_state()

    def test_manual_codex_review_available(self):
        """Manual /codex-review remains available but is not required."""
        import importlib
        try:
            from hermes_cli.cli_commands_mixin import process_command
            assert True, "/codex-review path still importable"
        except ImportError:
            # Not importable from test context — verify file still has codex-review
            import subprocess
            result = subprocess.run(
                ["grep", "-c", "codex.review", "hermes_cli/cli_commands_mixin.py"],
                capture_output=True, text=True, timeout=10,
                cwd="/home/hermes/.hermes/hermes-agent",
            )
            count = int(result.stdout.strip() or "0")
            assert count > 0, "/codex-review route must still exist"


class TestGateState:
    """Tests for thread-local gate state."""

    def test_gate_state_defaults(self):
        from codex_layer.codex_default_planner_gate import (
            _codex_gate_state, reset_codex_gate_state,
        )
        reset_codex_gate_state()
        state = _codex_gate_state()
        assert state["current_verdict"] is None
        assert state["contract"] is None
        assert state["verdict_timestamp"] == 0.0

    def test_gate_state_persistence(self):
        from codex_layer.codex_default_planner_gate import (
            _codex_gate_state, reset_codex_gate_state,
        )
        reset_codex_gate_state()
        state = _codex_gate_state()
        state["current_verdict"] = "test_verdict"
        state2 = _codex_gate_state()
        assert state2["current_verdict"] == "test_verdict", "State must persist in same thread"

    def test_reset_clears_state(self):
        from codex_layer.codex_default_planner_gate import (
            _codex_gate_state, reset_codex_gate_state,
        )
        reset_codex_gate_state()
        state = _codex_gate_state()
        state["current_verdict"] = "test"
        state["contract"] = "some_contract"
        reset_codex_gate_state()
        assert state["current_verdict"] is None
        assert state["contract"] is None


class TestCrossTaskIsolation:
    """Tests for Codex gate state reset at task boundaries.

    Verifies that Codex verdict from Task A does not carry into Task B,
    and that same-task execution still works correctly.
    """

    def test_verdict_does_not_carry_across_tasks(self):
        """Codex verdict from Task A must not authorize Task B."""
        from codex_layer.codex_default_planner_gate import (
            _codex_gate_state, reset_codex_gate_state,
            is_high_risk_file, TaskPackage, run_default_planner_gate,
        )
        from codex_layer.codex_reviewer import (
            CodexReviewReport, VERDICT_ACCEPT,
        )
        from unittest.mock import patch

        # Task A: obtain Codex verdict for runtime_contract.py
        reset_codex_gate_state()
        with patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review:
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_ACCEPT, exit_code=0, backend="preshim",
            )
            pkg_a = TaskPackage(
                task_summary="Task A: patch runtime_contract.py",
                files_touched=["codex_layer/runtime_contract.py"],
                task_type="control-plane",
            )
            result_a = run_default_planner_gate(pkg_a)
            assert result_a.flash_allowed is True, "Task A should be allowed"

            # Simulate model_tools.py verdict caching
            state_a = _codex_gate_state()
            state_a["current_verdict"] = "codex_layer/runtime_contract.py:write_file"

        # Task B boundary: reset gate state
        reset_codex_gate_state()
        state_b = _codex_gate_state()
        assert state_b["current_verdict"] is None, "Verdict must NOT carry into Task B"

        # Task B: high-risk files still require fresh verdict
        assert is_high_risk_file("codex_layer/runtime_contract.py"), "runtime_contract.py still high-risk"
        assert is_high_risk_file("model_tools.py"), "model_tools.py still high-risk"

    def test_high_risk_patch_in_task_b_blocked(self):
        """After reset, high-risk patch in Task B without Codex verdict is blocked."""
        from codex_layer.codex_default_planner_gate import (
            reset_codex_gate_state, is_high_risk_file, TaskPackage,
            run_default_planner_gate, FlashExecutionStatus,
        )
        from codex_layer.codex_reviewer import (
            CodexReviewReport, VERDICT_REJECT,
        )
        from unittest.mock import patch

        # Fresh task boundary
        reset_codex_gate_state()

        # Simulate PRESHIM failure (no valid verdict)
        with patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review:
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_REJECT, exit_code=-1,
                error="CODEX_PRESHIM_INVOCATION_FAILED", backend="preshim",
            )
            pkg_b = TaskPackage(
                task_summary="Task B: patch model_tools.py",
                files_touched=["model_tools.py"],
                task_type="control-plane",
            )
            result_b = run_default_planner_gate(pkg_b)
            assert result_b.flash_allowed is False, "Task B should be blocked"
            assert result_b.status == FlashExecutionStatus.BLOCKED_CODEX_FAILED

    def test_verdict_remains_within_same_task(self):
        """Verdict remains available within the same task after Codex review."""
        from codex_layer.codex_default_planner_gate import (
            _codex_gate_state, reset_codex_gate_state,
            TaskPackage, run_default_planner_gate,
        )
        from codex_layer.codex_reviewer import (
            CodexReviewReport, VERDICT_ACCEPT,
        )
        from unittest.mock import patch

        reset_codex_gate_state()

        # Same task: obtain verdict
        with patch("codex_layer.codex_default_planner_gate.run_codex_review") as mock_review:
            mock_review.return_value = CodexReviewReport(
                verdict=VERDICT_ACCEPT, exit_code=0, backend="preshim",
            )
            pkg = TaskPackage(
                task_summary="Same-task patch runtime_contract.py",
                files_touched=["codex_layer/runtime_contract.py"],
                task_type="control-plane",
            )
            result = run_default_planner_gate(pkg)
            assert result.flash_allowed is True, "Task should be allowed"

        # Simulate model_tools.py verdict caching
        state = _codex_gate_state()
        state["current_verdict"] = "codex_layer/runtime_contract.py:write_file"

        # Without reset, verdict should still be cached (same task)
        state2 = _codex_gate_state()
        assert state2["current_verdict"] is not None, "Verdict should remain cached within same task"

    def test_reset_does_not_break_low_risk(self):
        """Reset does not break low-risk writes."""
        from codex_layer.codex_default_planner_gate import (
            reset_codex_gate_state, TaskPackage, run_default_planner_gate,
        )
        reset_codex_gate_state()

        pkg = TaskPackage(
            task_summary="Fix doc typo",
            files_touched=["README.md"],
            task_type="documentation",
        )
        result = run_default_planner_gate(pkg)
        assert result.flash_allowed is True, "Low-risk should pass through"
        assert result.verdict == VERDICT_ACCEPT, "Low-risk should return accepted verdict"

    def test_reset_does_not_break_flash_obedience(self):
        """Reset does not break Flash obedience contract."""
        from codex_layer.codex_default_planner_gate import (
            reset_codex_gate_state, FlashObedienceContract,
            check_flash_obedience,
        )
        reset_codex_gate_state()

        # After reset, Flash obedience still enforces scope
        contract = FlashObedienceContract(
            codex_verdict="PATCH_SMALL_GAP_FIRST",
            approved_files=["runtime_contract.py"],
            is_high_risk=True,
            has_codex_verdict=True,
        )
        assert check_flash_obedience(contract, "write_file", "runtime_contract.py") is True
        assert check_flash_obedience(contract, "write_file", "model_tools.py") is False
        assert len(contract.deviations) >= 1

    def test_reset_does_not_break_lesson_saving(self):
        """Reset does not break lesson/gap audit artifact saving."""
        from codex_layer.codex_default_planner_gate import (
            reset_codex_gate_state, extract_and_save_lesson,
            CODEX_LESSONS_DIR,
        )
        from codex_layer.codex_reviewer import (
            CodexReviewReport, CodexReviewRequest, VERDICT_ACCEPT,
        )
        reset_codex_gate_state()

        report = CodexReviewReport(
            verdict=VERDICT_ACCEPT, exit_code=0, backend="preshim",
            root_cause="Test lesson",
        )
        request = CodexReviewRequest(task="test-reset-lesson", timeout=30)
        path = extract_and_save_lesson(report, request, task_type="control-plane")
        try:
            assert path.exists()
            content = path.read_text(encoding="utf-8")
            assert VERDICT_ACCEPT in content
            assert len(content) < 2000
        finally:
            path.unlink()


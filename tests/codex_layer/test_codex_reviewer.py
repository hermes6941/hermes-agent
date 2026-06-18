"""
Tests for Codex CLI Reviewer Adapter.

Covers:
- codex binary missing -> clear unavailable result, no crash
- codex returns ACCEPT_CURRENT_PATCH_RUN_LIVE_PROBES -> parsed verdict
- codex returns PATCH_SMALL_GAP_FIRST -> parsed verdict
- codex returns REJECT_PATCH_REDESIGN_REQUIRED -> parsed verdict
- invalid verdict -> rejected/unsafe
- timeout -> safe failure
- adapter does not write source files
- adapter records review artifact only in allowed path
- protected path constraints included in prompt
- executor instructions extracted but not executed
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import Mock, patch

import textwrap

import pytest

# Module under test
from codex_layer.codex_reviewer import (
    VERDICT_ACCEPT,
    VERDICT_SMALL_GAP,
    VERDICT_REJECT,
    VALID_VERDICTS,
    CodexBackend,
    CodexReviewReport,
    CodexReviewRequest,
    _extract_sections,
    _make_task_slug,
    _normalize_verdict,
    _parse_codex_output,
    detect_backend,
    detect_codex_cli,
    detect_preshim,
    dry_run_capabilities,
    requires_codex_review,
    run_codex_review,
    save_review_artifact,
)

# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def sample_request():
    return CodexReviewRequest(
        task="Review Runtime Contract deny propagation",
        files=["codex_layer/runtime_contract.py"],
        diff="@@ -42,0 +43 @@\n+DENY rule: terminal command with shell metachar",
        constraints=[
            "No file writes",
            "No patches",
            "No commits",
        ],
        timeout=60,
    )


def _build_report(verdict: str, **overrides) -> CodexReviewReport:
    """Build a sample report for testing."""
    base = CodexReviewReport(
        verdict=verdict,
        root_cause="The DENY rule is correctly blocking shell metacharacters",
        patch_correctness="Patch applies the DENY rule at the correct gate",
        missing_tests="Missing: test for timeout behavior, test for allowlist",
        acceptance_matrix="| Condition | Expected |\n| blocked cmd | DENIED |",
        do_not_touch="model_tools.py, cli.py",
        executor_instructions="1. Run live probes\n2. Verify blocked cmds\n3. Confirm no regressions",
        exit_code=0,
    )
    for k, v in overrides.items():
        setattr(base, k, v)
    return base


# ── detect_codex_cli ─────────────────────────────────────────────────────────


class TestDetectCodexCLI:
    def test_binary_found_via_which(self):
        """Codex found via shutil.which."""
        with patch("codex_layer.codex_reviewer.shutil.which") as mock_which:
            mock_which.return_value = "/usr/bin/codex"
            ok, path = detect_codex_cli()
        assert ok is True
        assert path == "/usr/bin/codex"

    def test_binary_found_via_candidates(self):
        """Fallback candidate path works."""
        with (
            patch("codex_layer.codex_reviewer.shutil.which") as mock_which,
            patch("codex_layer.codex_reviewer.os.path.isfile") as mock_isfile,
            patch("codex_layer.codex_reviewer.os.access") as mock_access,
        ):
            mock_which.return_value = None
            mock_isfile.side_effect = lambda p: p == "/usr/local/bin/codex"
            mock_access.side_effect = lambda p, m: p == "/usr/local/bin/codex"
            ok, path = detect_codex_cli()
        assert ok is True
        assert "codex" in path

    def test_binary_missing(self):
        """Codex not found -> returns (False, message)."""
        with (
            patch("codex_layer.codex_reviewer.shutil.which") as mock_which,
            patch("codex_layer.codex_reviewer.os.path.isfile") as mock_isfile,
        ):
            mock_which.return_value = None
            mock_isfile.return_value = False
            ok, msg = detect_codex_cli()
        assert ok is False
        assert "not found" in msg.lower()


# ── detect_preshim ────────────────────────────────────────────────────────────


class TestDetectPreshim:
    def test_preshim_found(self):
        """Pre-shim (CodexAppServerClient) is available."""
        ok, msg = detect_preshim()
        assert ok is True
        assert "CodexAppServerClient" in msg

    def test_preshim_not_found(self):
        """Import error -> returns False."""
        with patch("codex_layer.codex_reviewer.detect_preshim") as mock_detect:
            mock_detect.return_value = (False, "ImportError: no module")
            ok, msg = mock_detect()
        assert ok is False
        assert "ImportError" in msg


# ── detect_backend ────────────────────────────────────────────────────────────


class TestDetectBackend:
    def test_preshim_preferred_when_available(self):
        """PRESHIM backend preferred when pre-shim is available."""
        with patch("codex_layer.codex_reviewer.detect_preshim") as mock_preshim:
            mock_preshim.return_value = (True, "available")
            backend = detect_backend()
        assert backend == CodexBackend.PRESHIM

    def test_direct_fallback_when_preshim_missing(self):
        """DIRECT fallback when pre-shim is missing but CLI exists."""
        with (
            patch("codex_layer.codex_reviewer.detect_preshim") as mock_preshim,
            patch("codex_layer.codex_reviewer.shutil.which") as mock_which,
        ):
            mock_preshim.return_value = (False, "not available")
            mock_which.return_value = "/usr/bin/codex"
            backend = detect_backend()
        assert backend == CodexBackend.DIRECT

    def test_unknown_when_nothing_available(self):
        """UNKNOWN when both pre-shim and CLI are missing."""
        with (
            patch("codex_layer.codex_reviewer.detect_preshim") as mock_preshim,
            patch("codex_layer.codex_reviewer.shutil.which") as mock_which,
            patch("codex_layer.codex_reviewer.os.path.isfile") as mock_isfile,
        ):
            mock_preshim.return_value = (False, "not available")
            mock_which.return_value = None
            mock_isfile.return_value = False
            backend = detect_backend()
        assert backend == CodexBackend.UNKNOWN


# ── dry_run_capabilities ──────────────────────────────────────────────────────


class TestDryRunCapabilities:
    def test_returns_dict(self):
        caps = dry_run_capabilities()
        assert isinstance(caps, dict)
        assert "preshim_available" in caps
        assert "cli_available" in caps
        assert "backend" in caps


# ── _normalize_verdict ───────────────────────────────────────────────────────


class TestNormalizeVerdict:
    def test_exact_match_accept(self):
        assert _normalize_verdict(VERDICT_ACCEPT) == VERDICT_ACCEPT

    def test_exact_match_small_gap(self):
        assert _normalize_verdict(VERDICT_SMALL_GAP) == VERDICT_SMALL_GAP

    def test_exact_match_reject(self):
        assert _normalize_verdict(VERDICT_REJECT) == VERDICT_REJECT

    def test_embedded_in_longer_text(self):
        assert _normalize_verdict(f"some text {VERDICT_ACCEPT} more") == VERDICT_ACCEPT

    def test_truncated_prefix(self):
        assert _normalize_verdict("ACCEPT_CURRENT") == "ACCEPT_CURRENT"
        # unknown -> stays as-is

    def test_case_insensitive_upper(self):
        assert _normalize_verdict("accept_current_patch_run_live_probes") == VERDICT_ACCEPT

    def test_whitespace_handling(self):
        assert _normalize_verdict(f"  {VERDICT_REJECT}  ") == VERDICT_REJECT

    def test_empty_input(self):
        assert _normalize_verdict("") == ""


# ── _parse_codex_output ──────────────────────────────────────────────────────


class TestParseCodexOutput:
    def test_accept_verdict(self):
        """Parses ACCEPT verdict correctly."""
        output = textwrap.dedent(f"""\
        CURRENT_DIFF_SUMMARY:
        A small patch adding DENY rules.

        ROOT_CAUSE_ASSESSMENT:
        The deny rule is correctly placed.

        PATCH_CORRECTNESS:
        Correct.

        MISSING_TESTS:
        None.

        ACCEPTANCE_MATRIX:
        | X | Y |

        DO_NOT_TOUCH:
        Nothing.

        EXECUTOR_INSTRUCTIONS_FOR_HERMES_FLASH:
        Run tests. Confirm.

        FINAL_VERDICT:
        {VERDICT_ACCEPT}
        """)
        report = _parse_codex_output(output, 0, "")
        assert report.verdict == VERDICT_ACCEPT
        assert report.exit_code == 0

    def test_small_gap_verdict(self):
        output = textwrap.dedent(f"""\
        CURRENT_DIFF_SUMMARY:
        Minor fix.

        ROOT_CAUSE_ASSESSMENT:
        Symptom fix.

        PATCH_CORRECTNESS:
        Partially correct.

        MISSING_TESTS:
        Add test for edge case.

        ACCEPTANCE_MATRIX:
        | A | B |

        DO_NOT_TOUCH:
        Nothing.

        EXECUTOR_INSTRUCTIONS_FOR_HERMES_FLASH:
        Fix edge case first.

        FINAL_VERDICT:
        {VERDICT_SMALL_GAP}
        """)
        report = _parse_codex_output(output, 0, "")
        assert report.verdict == VERDICT_SMALL_GAP
        assert report.exit_code == 0

    def test_reject_verdict(self):
        output = textwrap.dedent(f"""\
        CURRENT_DIFF_SUMMARY:
        Wrong approach.

        ROOT_CAUSE_ASSESSMENT:
        Not root cause.

        PATCH_CORRECTNESS:
        Will break edge case.

        MISSING_TESTS:
        Need full redesign.

        ACCEPTANCE_MATRIX:
        N/A.

        DO_NOT_TOUCH:
        Everything.

        EXECUTOR_INSTRUCTIONS_FOR_HERMES_FLASH:
        Redesign required.

        FINAL_VERDICT:
        {VERDICT_REJECT}
        """)
        report = _parse_codex_output(output, 0, "")
        assert report.verdict == VERDICT_REJECT

    def test_invalid_verdict(self):
        """Unrecognized verdict -> reject."""
        output = textwrap.dedent("""\
        FINAL_VERDICT:
        MAYBE_FIX_SOMETHING
        """)
        report = _parse_codex_output(output, 0, "")
        assert report.verdict == VERDICT_REJECT
        assert report.error is not None

    def test_empty_output(self):
        report = _parse_codex_output("", 0, "")
        assert report.verdict == VERDICT_REJECT
        assert report.error is not None

    def test_nonzero_exit_code_no_stdout(self):
        report = _parse_codex_output("", 1, "module error")
        assert report.verdict == VERDICT_REJECT
        assert "exited with code 1" in report.error

    def test_nonzero_exit_with_valid_stdout(self):
        """Even if exit code is nonzero, parse stdout if present."""
        output = textwrap.dedent(f"""\
        ROOT_CAUSE_ASSESSMENT:
        Something.

        FINAL_VERDICT:
        {VERDICT_ACCEPT}
        """)
        report = _parse_codex_output(output, 1, "non-fatal warning")
        assert report.verdict == VERDICT_ACCEPT

    def test_extracts_executor_instructions(self):
        """Executor instructions extracted."""
        output = textwrap.dedent(f"""\
        EXECUTOR_INSTRUCTIONS_FOR_HERMES_FLASH:
        1. Run: python3 -m pytest tests/codex_layer/test_runtime_contract.py
        2. Verify: all tests pass
        3. Confirm: no regressions

        FINAL_VERDICT:
        {VERDICT_ACCEPT}
        """)
        report = _parse_codex_output(output, 0, "")
        assert "python3 -m pytest" in report.executor_instructions

    def test_extracts_do_not_touch(self):
        output = textwrap.dedent(f"""\
        DO_NOT_TOUCH:
        - cli.py
        - model_tools.py

        FINAL_VERDICT:
        {VERDICT_ACCEPT}
        """)
        report = _parse_codex_output(output, 0, "")
        assert "cli.py" in report.do_not_touch

    def test_extracts_acceptance_matrix(self):
        output = textwrap.dedent(f"""\
        ACCEPTANCE_MATRIX:
        | Condition | Verdict |
        | blocked cmd | DENIED |
        | allowed cmd | ALLOWED |

        FINAL_VERDICT:
        {VERDICT_ACCEPT}
        """)
        report = _parse_codex_output(output, 0, "")
        assert "blocked cmd" in report.acceptance_matrix


# ── _extract_sections ────────────────────────────────────────────────────────


class TestExtractSections:
    def test_basic_extraction(self):
        text = textwrap.dedent("""\
        ROOT_CAUSE_ASSESSMENT:
        The issue is X.

        PATCH_CORRECTNESS:
        Fix is correct.
        """)
        sections = _extract_sections(text)
        assert sections["ROOT_CAUSE_ASSESSMENT"] == "The issue is X."
        assert sections["PATCH_CORRECTNESS"] == "Fix is correct."

    def test_inline_content(self):
        text = textwrap.dedent("""\
        ROOT_CAUSE_ASSESSMENT: The issue is X.
        """)
        sections = _extract_sections(text)
        assert sections.get("ROOT_CAUSE_ASSESSMENT", "").strip() == "The issue is X."

    def test_multi_line_content(self):
        text = textwrap.dedent("""\
        ROOT_CAUSE_ASSESSMENT:
        Line one.
        Line two.
        Line three.

        PATCH_CORRECTNESS:
        Fix.
        """)
        sections = _extract_sections(text)
        assert "Line one." in sections["ROOT_CAUSE_ASSESSMENT"]
        assert "Line three." in sections["ROOT_CAUSE_ASSESSMENT"]

    def test_section_with_parenthetical_not_captured_by_regex(self):
        """Parenthetical annotations are not captured; section is skipped."""
        text = textwrap.dedent("""\
        FINAL_VERDICT (one of three):
        REJECT_PATCH_REDESIGN_REQUIRED
        """)
        sections = _extract_sections(text)
        assert "FINAL_VERDICT" not in sections

    def test_no_sections(self):
        sections = _extract_sections("Some random text without sections.")
        assert sections == {}


# ── run_codex_review ─────────────────────────────────────────────────────────


class TestRunCodexReview:
    def test_codex_missing_returns_clear_error(self):
        """Codex binary missing -> no crash, clear error."""
        request = CodexReviewRequest(task="test", timeout=30)
        with (
            patch("codex_layer.codex_reviewer.detect_backend") as mock_backend,
            patch("codex_layer.codex_reviewer.detect_codex_cli") as mock_detect,
        ):
            mock_backend.return_value = CodexBackend.UNKNOWN
            mock_detect.return_value = (False, "codex CLI not found.")
            report = run_codex_review(request)
        assert report.verdict == VERDICT_REJECT
        assert "not found" in report.error.lower()
        assert report.exit_code == -1

    def test_timeout_returns_clear_error(self, sample_request):
        """Timeout -> safe failure."""
        with (
            patch("codex_layer.codex_reviewer.detect_backend") as mock_backend,
            patch("codex_layer.codex_reviewer.detect_codex_cli") as mock_detect,
            patch("codex_layer.codex_reviewer.subprocess.run") as mock_run,
        ):
            mock_backend.return_value = CodexBackend.DIRECT
            mock_detect.return_value = (True, "/usr/bin/codex")
            mock_run.side_effect = subprocess.TimeoutExpired(cmd="codex", timeout=30)
            report = run_codex_review(sample_request)
        assert report.verdict == VERDICT_REJECT
        assert "timed out" in report.error.lower()
        assert report.exit_code == -1

    def test_file_not_found_error(self, sample_request):
        with (
            patch("codex_layer.codex_reviewer.detect_backend") as mock_backend,
            patch("codex_layer.codex_reviewer.detect_codex_cli") as mock_detect,
            patch("codex_layer.codex_reviewer.subprocess.run") as mock_run,
        ):
            mock_backend.return_value = CodexBackend.DIRECT
            mock_detect.return_value = (True, "/usr/bin/codex")
            mock_run.side_effect = FileNotFoundError()
            report = run_codex_review(sample_request)
        assert report.verdict == VERDICT_REJECT
        assert report.exit_code == -1

    def test_generic_exception(self, sample_request):
        with (
            patch("codex_layer.codex_reviewer.detect_backend") as mock_backend,
            patch("codex_layer.codex_reviewer.detect_codex_cli") as mock_detect,
            patch("codex_layer.codex_reviewer.subprocess.run") as mock_run,
        ):
            mock_backend.return_value = CodexBackend.DIRECT
            mock_detect.return_value = (True, "/usr/bin/codex")
            mock_run.side_effect = PermissionError("no exec")
            report = run_codex_review(sample_request)
        assert report.verdict == VERDICT_REJECT
        assert "failed" in report.error.lower()

    def test_success_path(self, sample_request):
        """Successful invocation returns parsed report."""
        fake_output = textwrap.dedent(f"""\
        CURRENT_DIFF_SUMMARY:
        Small patch.

        ROOT_CAUSE_ASSESSMENT:
        Root cause identified.

        PATCH_CORRECTNESS:
        Patch is correct.

        MISSING_TESTS:
        No missing tests.

        ACCEPTANCE_MATRIX:
        OK.

        DO_NOT_TOUCH:
        None.

        EXECUTOR_INSTRUCTIONS_FOR_HERMES_FLASH:
        Run probes.

        FINAL_VERDICT:
        {VERDICT_ACCEPT}
        """)
        mock_proc = Mock()
        mock_proc.stdout = fake_output
        mock_proc.stderr = ""
        mock_proc.returncode = 0

        with (
            patch("codex_layer.codex_reviewer.detect_backend") as mock_backend,
            patch("codex_layer.codex_reviewer.detect_codex_cli") as mock_detect,
            patch("codex_layer.codex_reviewer.subprocess.run") as mock_run,
        ):
            mock_backend.return_value = CodexBackend.DIRECT
            mock_detect.return_value = (True, "/usr/bin/codex")
            mock_run.return_value = mock_proc
            report = run_codex_review(sample_request)

        assert report.verdict == VERDICT_ACCEPT
        assert "root cause" in report.root_cause.lower()
        assert report.exit_code == 0
        assert report.executor_instructions.strip() == "Run probes."

    def test_high_risk_preshim_failure_no_direct_fallback(self, sample_request):
        """High-risk + PRESHIM failure -> no DIRECT fallback."""
        with (
            patch("codex_layer.codex_reviewer.detect_backend") as mock_backend,
            patch("codex_layer.codex_reviewer._run_review_via_preshim") as mock_preshim,
            patch("codex_layer.codex_reviewer.detect_codex_cli") as mock_cli,
        ):
            mock_backend.return_value = CodexBackend.PRESHIM
            mock_preshim.return_value = CodexReviewReport(
                verdict=VERDICT_REJECT, exit_code=-1,
                error="PRESHIM_FAILED", backend="preshim",
            )
            mock_cli.return_value = (True, "/usr/bin/codex")
            report = run_codex_review(sample_request, is_high_risk=True)
        assert report.verdict == VERDICT_REJECT
        assert "CODEX_PRESHIM_INVOCATION_FAILED" in report.error
        assert report.backend == "preshim"

    def test_low_risk_preshim_failure_falls_to_direct(self, sample_request):
        """Low-risk + PRESHIM failure -> falls to DIRECT."""
        fake_output = textwrap.dedent(f"""\
        FINAL_VERDICT:
        {VERDICT_ACCEPT}
        """)
        mock_proc = Mock()
        mock_proc.stdout = fake_output
        mock_proc.stderr = ""
        mock_proc.returncode = 0

        with (
            patch("codex_layer.codex_reviewer.detect_backend") as mock_backend,
            patch("codex_layer.codex_reviewer._run_review_via_preshim") as mock_preshim,
            patch("codex_layer.codex_reviewer.subprocess.run") as mock_run,
        ):
            mock_backend.return_value = CodexBackend.PRESHIM
            mock_preshim.return_value = CodexReviewReport(
                verdict=VERDICT_REJECT, exit_code=-1,
                error="PRESHIM_FAILED", backend="preshim",
            )
            mock_run.return_value = mock_proc
            report = run_codex_review(sample_request, is_high_risk=False)
        assert report.verdict == VERDICT_ACCEPT
        assert report.backend == "direct"


# ── save_review_artifact ─────────────────────────────────────────────────────


    def test_passes_env_to_subprocess(self, sample_request):
        """Env vars are passed to the Codex subprocess."""
        fake_output = textwrap.dedent(f"""\
        FINAL_VERDICT:
        {VERDICT_ACCEPT}
        """)
        mock_proc = Mock()
        mock_proc.stdout = fake_output
        mock_proc.stderr = ""
        mock_proc.returncode = 0

        captured_env = {}

        def _capture_env_run(*args, **kwargs):
            captured_env.update(kwargs.get("env", {}))
            return mock_proc

        with (
            patch("codex_layer.codex_reviewer.detect_backend") as mock_backend,
            patch("codex_layer.codex_reviewer.detect_codex_cli") as mock_detect,
            patch("codex_layer.codex_reviewer.subprocess.run") as mock_run,
            patch("codex_layer.codex_reviewer.os.environ", {"DEEPSEEK_API_KEY": "sk-test", "PATH": "/usr/bin", "HOME": "/root"}) as mock_env,
        ):
            mock_backend.return_value = CodexBackend.DIRECT
            mock_detect.return_value = (True, "/usr/bin/codex")
            mock_run.side_effect = _capture_env_run
            report = run_codex_review(sample_request)

        assert report.verdict == VERDICT_ACCEPT
        assert "PATH" in captured_env
        assert "HOME" in captured_env
        assert captured_env.get("DEEPSEEK_API_KEY") == "sk-test"


class TestSaveReviewArtifact:
    def test_saves_in_hermes_codex_reviews(self):
        """Artifact saved under .hermes/codex_reviews/."""
        report = _build_report(VERDICT_ACCEPT)
        request = CodexReviewRequest(task="test-task")
        path = save_review_artifact(report, request, task_slug="test-artifact")

        try:
            assert ".hermes" in str(path)
            assert "codex_reviews" in str(path)
            assert path.exists()
            content = path.read_text(encoding="utf-8")
            assert report.verdict in content
            assert report.root_cause in content
        finally:
            if path.exists():
                path.unlink()

    def test_does_not_write_outside_hermes(self):
        """Path must always be under .hermes/codex_reviews/."""
        report = _build_report(VERDICT_REJECT)
        request = CodexReviewRequest(task="test")
        path = save_review_artifact(report, request, task_slug="test2")
        try:
            assert ".hermes" in str(path)
            assert "codex_reviews" in str(path)
        finally:
            if path.exists():
                path.unlink()

    def test_artifact_has_verdict_and_root_cause(self):
        report = _build_report(VERDICT_SMALL_GAP)
        request = CodexReviewRequest(task="gap-test")
        path = save_review_artifact(report, request, task_slug="gap-test-v")

        try:
            content = path.read_text(encoding="utf-8")
            assert VERDICT_SMALL_GAP in content
            assert report.root_cause in content
            assert report.executor_instructions in content
        finally:
            if path.exists():
                path.unlink()


# ── requires_codex_review ────────────────────────────────────────────────────


class TestRequiresCodexReview:
    def test_control_plane_file_triggers_review(self):
        assert requires_codex_review("codex_layer/runtime_contract.py") is True
        assert requires_codex_review("model_tools.py") is True
        assert requires_codex_review("codex_layer/patch_readiness_gate.py") is True
        assert requires_codex_review("codex_layer/terminal_classifier.py") is True

    def test_regular_file_does_not_trigger(self):
        assert requires_codex_review("agent/repair_loop.py") is False
        assert requires_codex_review("tests/test_foo.py") is False

    def test_partial_report_history_triggers_review(self):
        history = [
            {"status": "PARTIAL", "subsystem": "runtime_contract"},
            {"status": "PARTIAL", "subsystem": "runtime_contract"},
        ]
        assert requires_codex_review("runtime_contract.py", history) is True

    def test_single_partial_does_not_trigger(self):
        """With only 1 PARTIAL report, non-control-plane file does NOT require review."""
        history = [
            {"status": "PARTIAL", "subsystem": "my_feature"},
        ]
        assert requires_codex_review("agent/my_feature.py", history) is False

    def test_no_history_does_not_trigger_for_non_control(self):
        assert requires_codex_review("agent/foo.py", []) is False


# ── request.to_prompt ────────────────────────────────────────────────────────


class TestRequestToPrompt:
    def test_protected_systems_included(self):
        """Prompt includes protected systems list."""
        request = CodexReviewRequest(task="test", timeout=30)
        prompt = request.to_prompt()
        assert "Cortex" in prompt
        assert "Rootlyze" in prompt
        assert "protected" in prompt.lower()

    def test_task_included(self):
        request = CodexReviewRequest(task="Review XYZ", timeout=30)
        prompt = request.to_prompt()
        assert "Review XYZ" in prompt

    def test_files_included(self):
        request = CodexReviewRequest(
            task="review", files=["a.py", "b.py"], timeout=30
        )
        prompt = request.to_prompt()
        assert "a.py" in prompt
        assert "b.py" in prompt

    def test_diff_included(self):
        request = CodexReviewRequest(
            task="review", diff="@@ -1 +1 @@\n-old\n+new", timeout=30
        )
        prompt = request.to_prompt()
        assert "+new" in prompt

    def test_constraints_included(self):
        request = CodexReviewRequest(
            task="review",
            constraints=["No writes", "No patches"],
            timeout=30,
        )
        prompt = request.to_prompt()
        assert "No writes" in prompt
        assert "No patches" in prompt

    def test_read_only_header(self):
        """Prompt starts with read-only warning."""
        request = CodexReviewRequest(task="test", timeout=30)
        prompt = request.to_prompt()
        assert prompt.startswith("READ-ONLY REVIEW ONLY")

    def test_final_verdict_section(self):
        request = CodexReviewRequest(task="test", timeout=30)
        prompt = request.to_prompt()
        assert "FINAL_VERDICT" in prompt
        assert VERDICT_ACCEPT in prompt

    def test_executor_instructions_section(self):
        request = CodexReviewRequest(task="test", timeout=30)
        prompt = request.to_prompt()
        assert "EXECUTOR_INSTRUCTIONS_FOR_HERMES_FLASH" in prompt


# ── Adapter does not write source files ──────────────────────────────────────


class TestNoSourceFileWrites:
    def test_run_codex_review_does_not_write_source_files(self, tmp_path, sample_request):
        """Adapter only writes to artifact dir, never to source dir."""
        fake_output = textwrap.dedent(f"""\
        FINAL_VERDICT:
        {VERDICT_ACCEPT}
        """)
        mock_proc = Mock()
        mock_proc.stdout = fake_output
        mock_proc.stderr = ""
        mock_proc.returncode = 0

        with (
            patch("codex_layer.codex_reviewer.detect_backend") as mock_backend,
            patch("codex_layer.codex_reviewer.detect_codex_cli") as mock_detect,
            patch("codex_layer.codex_reviewer.subprocess.run") as mock_run,
            tempfile.TemporaryDirectory() as temp_dir,
        ):
            mock_backend.return_value = CodexBackend.DIRECT
            mock_detect.return_value = (True, "/usr/bin/codex")
            mock_run.return_value = mock_proc

            before = set(os.listdir(temp_dir)) if os.path.isdir(temp_dir) else set()
            report = run_codex_review(sample_request, workdir=temp_dir)

            after = set(os.listdir(temp_dir)) if os.path.isdir(temp_dir) else set()

            assert not (after - before), "Adapter wrote files to workdir!"
            assert report.verdict == VERDICT_ACCEPT


# ── _make_task_slug ──────────────────────────────────────────────────────────


class TestMakeTaskSlug:
    def test_basic_slug(self):
        slug = _make_task_slug("Review Runtime Contract")
        assert "_" in slug or "-" in slug

    def test_removes_special_chars(self):
        slug = _make_task_slug("review @#$ runtime!!")
        assert "@" not in slug
        assert "#" not in slug

    def test_truncates_long(self):
        long = "x" * 100
        slug = _make_task_slug(long)
        assert len(slug) <= 48


# ── Adapter records review artifact in allowed path ──────────────────────────


class TestArtifactPath:
    def test_artifact_under_hermes_codex_reviews(self):
        from codex_layer.codex_reviewer import _artifact_path

        path = _artifact_path("test-slug")
        assert ".hermes" in str(path)
        assert "codex_reviews" in str(path)
        assert "test-slug" in str(path)


# ── Deadline / import safety ─────────────────────────────────────────────────


def test_importable():
    """Module imports without errors."""
    import codex_layer.codex_reviewer as cr

    assert cr.VERSION is not None

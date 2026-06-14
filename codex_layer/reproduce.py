"""Test reproduction — runs the failing test before patch generation.

Matches Codex CLI's first step: reproduce the bug, capture the actual
failure signal (traceback, assertion, error type), and use it as
primary input to the repair pipeline.

Pure stdlib + git CLI. Zero Hermes deps.
"""
import logging, os, re, subprocess, tempfile
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class FailureEvidence:
    """Evidence captured from reproducing a test failure at parent commit."""
    reproduced: bool = False          # True if test was run
    exit_code: int = -1               # pytest exit code (1 = test failure, 0 = pass)
    exception_type: str = ""          # e.g. "AssertionError", "KeyError"
    failing_line: str = ""            # line number where failure occurred
    failing_file: str = ""            # file path where failure occurred
    assertion_message: str = ""       # assert message or error message
    traceback: str = ""               # full traceback (last 50 lines)
    stdout: str = ""                  # full stdout
    stderr: str = ""                  # full stderr
    failing_test_name: str = ""       # name of the failing test
    error: str = ""                   # human-readable error description


# ── Helpers ───────────────────────────────────────────────────────────────


def _worktree_add(path: str, commit: str, repo_path: str) -> bool:
    """Create a temporary git worktree at *commit*."""
    try:
        r = subprocess.run(
            ["git", "worktree", "add", "--detach", path, commit],
            capture_output=True, text=True, timeout=30, cwd=repo_path,
        )
        return r.returncode == 0
    except Exception as exc:
        logger.debug("worktree add failed: %s", exc)
        return False


def _worktree_remove(path: str, repo_path: str) -> None:
    """Remove a temporary git worktree."""
    try:
        subprocess.run(
            ["git", "worktree", "remove", "--force", path],
            capture_output=True, timeout=30, cwd=repo_path,
        )
    except Exception as exc:
        logger.debug("worktree remove failed: %s", exc)


_TB_PATTERNS = [
    re.compile(r"^(?:E\s+)?(?:Traceback|.+Error|.+Exception)", re.MULTILINE),
    re.compile(r"^(?:E\s+)?(?:assert |raise |KeyError|ValueError|TypeError|IndexError|AttributeError|ImportError|ModuleNotFoundError|SyntaxError|IndentationError|NameError|RuntimeError|RecursionError|StopIteration|FloatingPointError|OverflowError|ZeroDivisionError)", re.MULTILINE),
]

_FAILING_TEST_RE = re.compile(
    r"^(?:FAILED|ERROR)\s+\S+::(\S+)", re.MULTILINE
)

_ASSERTION_RE = re.compile(
    r"^(?:E\s+)?assert\s+(.+)$", re.MULTILINE
)

_ERROR_TYPE_RE = re.compile(
    r"^(?:FAILED|ERROR)\s+\S+::\S+\s+-\s+(\w+(?:Error|Exception))", re.MULTILINE
)


def _parse_failure_output(stdout: str, stderr: str) -> FailureEvidence:
    """Parse test runner output into structured FailureEvidence."""
    evidence = FailureEvidence()
    combined = stdout + "\n" + stderr

    # Extract failing test name
    m = _FAILING_TEST_RE.search(combined)
    if m:
        evidence.failing_test_name = m.group(1)

    # Extract exception type
    m = _ERROR_TYPE_RE.search(combined)
    if m:
        evidence.exception_type = m.group(1)

    # Extract assertion message
    m = _ASSERTION_RE.search(combined)
    if m:
        evidence.assertion_message = m.group(1)[:200]

    # Extract traceback (last 2000 chars of error output)
    tb_lines = []
    for line in (stderr or stdout).splitlines():
        tb_lines.append(line)
    evidence.traceback = "\n".join(tb_lines[-50:])

    # Extract failing file:line
    file_line_re = re.search(
        r'File\s+"([^"]+)",\s+line\s+(\d+)', combined
    )
    if file_line_re:
        evidence.failing_file = file_line_re.group(1)
        evidence.failing_line = file_line_re.group(2)

    evidence.stdout = stdout[-2000:]
    evidence.stderr = stderr[-2000:]
    evidence.reproduced = True

    return evidence


# ── Main ──────────────────────────────────────────────────────────────────


def reproduce_failure(
    test_command: str,
    parent_commit: str,
    repo_path: str = ".",
    timeout: int = 120,
) -> FailureEvidence:
    """Run the failing test at the parent commit and capture failure evidence.

    Creates a temporary git worktree at *parent_commit* so the test runs
    in the exact pre-fix codebase. The worktree is cleaned up after.

    Args:
        test_command: Shell command to run the test (e.g. ``pytest tests/test_foo.py``).
        parent_commit: Git commit hash to check out the codebase at.
        repo_path: Path to the git repository root.
        timeout: Max seconds to wait for the test command.

    Returns:
        FailureEvidence with captured failure output.
    """
    evidence = FailureEvidence()

    if not test_command or not test_command.strip():
        evidence.error = "No test command provided"
        return evidence

    # Create temp worktree at parent commit
    tmpdir = tempfile.mkdtemp(prefix="reproduce_")
    try:
        if not _worktree_add(tmpdir, parent_commit, repo_path):
            evidence.error = f"Failed to create worktree at {parent_commit[:12]}"
            return evidence

        # Run the test
        try:
            r = subprocess.run(
                test_command,
                shell=True,
                capture_output=True, text=True,
                timeout=timeout, cwd=tmpdir,
            )
            evidence.exit_code = r.returncode
            evidence = _parse_failure_output(r.stdout, r.stderr)
            evidence.reproduced = True
        except subprocess.TimeoutExpired:
            evidence.error = f"Test timed out after {timeout}s"
        except Exception as exc:
            evidence.error = f"Test execution error: {exc}"

    finally:
        _worktree_remove(tmpdir, repo_path)
        try:
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)
        except Exception:
            pass

    return evidence

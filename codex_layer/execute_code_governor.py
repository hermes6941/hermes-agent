"""Execute Code Governor — source mutation guard for execute_code sandbox.

Pre-execution static payload scanning detects obvious file-write patterns.
Post-execution snapshot audit detects authorized changes.
Writes that would bypass Codex verdict/economy are blocked.

P0-G: execute_code cannot mutate high-risk source without Codex verdict + economy budget.
"""

from __future__ import annotations

import ast
import hashlib
import logging
import os
import re
from typing import Optional

logger = logging.getLogger(__name__)

# ── Source file write patterns (static scan) ────────────────────────────

# Python APIs that write files
SOURCE_WRITE_PATTERNS: list[re.Pattern] = [
    re.compile(r'open\(.*["\'].*\.py["\'].*[,\)]'),
    re.compile(r'Path\(.*["\'].*\.py["\'].*\)\.write_text'),
    re.compile(r'Path\(.*["\'].*\.py["\'].*\)\.write_bytes'),
    re.compile(r'with\s+open\(.*["\'].*\.py'),
    re.compile(r'open\(.*["\']'),
    re.compile(r'write_file_tool\('),
    re.compile(r'ft\.write_file_tool\('),
    re.compile(r'from\s+tools\.file_tools\s+import\s+.*write_file'),
    re.compile(r'from\s+tools\.file_tools.*import.*write_file'),
    re.compile(r'import\s+.*write_file'),
    re.compile(r'subprocess\.run\(.*codex'),
    re.compile(r'subprocess\.run\(.*python3?\s'),
    re.compile(r"subprocess\.run\(.*['\"]python3?['\"]"),
]

# Shell commands that write files
SHELL_WRITE_PATTERNS: list[re.Pattern] = [
    re.compile(r'python3?\s+-c.*open\(.*\.py.*write'),
    re.compile(r'python3?\s+-c.*Path\(.*\.py.*write_text'),
    re.compile(r'>\s*\S+\.py'),
    re.compile(r'>>\s*\S+\.py'),
    re.compile(r'cp\s+\S+\s+\S+\.py'),
    re.compile(r'mv\s+\S+\.py'),
    re.compile(r'sed\s+-i'),
    re.compile(r'rm\s+\S+\.py'),
    re.compile(r'cat\s*>'),
    re.compile(r'tee\s+\S+\.py'),
]

# Shell commands that are read-only (allowed)
READ_ONLY_SHELL_PATTERNS: list[re.Pattern] = [
    re.compile(r'python3?\s+-c.*print'),
    re.compile(r'python3?\s+-m\s+pytest'),
    re.compile(r'python3?\s+-c.*read'),
    re.compile(r'cat\s+\S+\.py'),
    re.compile(r'grep\s'),
    re.compile(r'find\s'),
    re.compile(r'ls\s'),
]

# File paths considered high-risk source
HIGH_RISK_SOURCE_PREFIXES = [
    "model_tools.py", "run_agent.py", "cli.py", "batch_runner.py",
    "agent/", "codex_layer/", "hermes_cli/", "tools/", "gateway/",
    "cron/", "hermes_cli/",
]

LOW_RISK_FILE_PREFIXES = [
    "/tmp/", "/dev/null", "tests/", "test_", ".md", ".txt", ".json", ".yaml", ".csv",
]

# ── Static scan ─────────────────────────────────────────────────────────


def has_source_write_pattern(code: str) -> bool:
    """Check if code contains patterns that could write source files.

    Returns True if any known file-write pattern is detected.
    """
    for pattern in SOURCE_WRITE_PATTERNS:
        if pattern.search(code):
            return True
    for pattern in SHELL_WRITE_PATTERNS:
        if pattern.search(code):
            return True
    return False


def extract_target_files(code: str) -> list[str]:
    """Extract likely target file paths from code.

    Returns list of detected file paths (may be partial matches).
    """
    targets: list[str] = []
    # Look for .py file paths in the code
    py_files = re.findall(r'["\']([^"\']*\.py)["\']', code)
    for f in py_files:
        if f not in targets:
            targets.append(f)
    return targets


def has_high_risk_target(code: str) -> bool:
    """Check if code targets any high-risk source file."""
    targets = extract_target_files(code)
    for target in targets:
        norm = target.replace("\\", "/").lstrip("/")
        for prefix in HIGH_RISK_SOURCE_PREFIXES:
            if norm == prefix or norm.startswith(prefix):
                return True
    return False


def has_low_risk_target(code: str) -> bool:
    """Check if code only targets low-risk locations like /tmp/."""
    targets = extract_target_files(code)
    if not targets:
        return True  # No file targets at all is safe
    for target in targets:
        norm = target.replace("\\", "/")
        is_low = any(norm.startswith(p) or norm.endswith(p) for p in LOW_RISK_FILE_PREFIXES)
        if not is_low:
            return False
    return True


def classify_execute_code(code: str) -> dict:
    """Classify an execute_code payload for governance.

    Returns dict with:
        - has_write_pattern: bool
        - has_high_risk_target: bool
        - has_low_risk_target: bool
        - target_files: list[str]
        - verdict_required: bool (True if high-risk write detected)
    """
    targets = extract_target_files(code)
    write_pattern = has_source_write_pattern(code)
    high_risk = has_high_risk_target(code)
    low_risk = has_low_risk_target(code)

    return {
        "has_write_pattern": write_pattern,
        "has_high_risk_target": high_risk,
        "has_low_risk_target": low_risk,
        "target_files": targets,
        "verdict_required": write_pattern and high_risk,
    }


# ── Pre-execution guard ─────────────────────────────────────────────────


def guard_execute_code(code: str, task_description: str = "") -> dict:
    """Run the execute_code guard: check Codex verdict + economy budget.

    Returns dict with:
        - allowed: bool
        - reason: str
        - status: str
    """
    classification = classify_execute_code(code)

    # No write pattern — always allowed (read-only)
    if not classification["has_write_pattern"]:
        return {"allowed": True, "reason": "Read-only execute_code", "status": "ALLOWED_READ_ONLY"}

    # Low-risk targets only (tmp, tests, docs) — allowed
    if classification["has_low_risk_target"] and not classification["has_high_risk_target"]:
        return {"allowed": True, "reason": "Low-risk target only", "status": "ALLOWED_LOW_RISK"}

    # High-risk or unknown target — require Codex verdict + economy
    # Check economy budget first
    try:
        from codex_layer.execution_economy_governor import (
            check_investigation_budget, get_ledger,
        )
        eco_ok, eco_msg = check_investigation_budget()
        if not eco_ok:
            return {
                "allowed": False,
                "reason": f"ECONOMY_BUDGET_EXCEEDED: {eco_msg}",
                "status": "BLOCKED_ECONOMY",
            }
    except Exception:
        pass  # Economy governor not available

    # Check Codex verdict for high-risk write
    try:
        from codex_layer.codex_default_planner_gate import (
            get_cached_verdict, run_default_planner_gate,
            is_high_risk_file, TaskPackage, FlashExecutionStatus,
        )

        targets = classification["target_files"]
        for target in targets:
            if is_high_risk_file(target):
                cached = get_cached_verdict(target, "write_file")
                if not cached:
                    pkg = TaskPackage(
                        task_summary=f"execute_code source write: {target}",
                        files_touched=[target],
                        task_type="control-plane",
                    )
                    try:
                        gate_result = run_default_planner_gate(pkg)
                        if not gate_result.flash_allowed:
                            status = gate_result.status.name if hasattr(gate_result.status, 'name') else str(gate_result.status)
                            return {
                                "allowed": False,
                                "reason": f"Codex gate blocked: {status} — {gate_result.reason}",
                                "status": "BLOCKED_CODEX",
                            }
                    except Exception as exc:
                        return {
                            "allowed": False,
                            "reason": f"Codex gate invocation failed: {exc}",
                            "status": "BLOCKED_CODEX_FAILED",
                        }
    except ImportError:
        # Gate not available — cannot verify, conservative: block
        if classification["has_high_risk_target"]:
            return {
                "allowed": False,
                "reason": "Codex gate not available, high-risk write blocked conservatively",
                "status": "BLOCKED_CODEX_NOT_AVAILABLE",
            }
    except Exception:
        pass

    # All checks passed
    return {"allowed": True, "reason": "All gates passed", "status": "ALLOWED"}


# ── Post-execution mutation audit ───────────────────────────────────────


_MUTATION_SNAPSHOT: dict[str, str] = {}


def snapshot_source_files() -> dict[str, str]:
    """Take SHA256 snapshot of all tracked Python source files.

    Returns dict of {file_path: sha256_hex}.
    """
    try:
        import subprocess
        result = subprocess.run(
            ["git", "ls-files", "--", "*.py"],
            capture_output=True, text=True, timeout=10,
            cwd=_find_repo_root(),
        )
        files = [f for f in result.stdout.strip().split("\n") if f]
    except Exception:
        files = []

    snapshot: dict[str, str] = {}
    for f in files:
        path = os.path.join(_find_repo_root(), f)
        if os.path.isfile(path):
            try:
                with open(path, "rb") as fh:
                    snapshot[f] = hashlib.sha256(fh.read()).hexdigest()
            except Exception:
                pass
    return snapshot


def _find_repo_root() -> str:
    """Find the git repo root."""
    try:
        import subprocess
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=5,
        )
        return result.stdout.strip()
    except Exception:
        return os.getcwd()


def detect_mutations(before: dict[str, str]) -> dict[str, str]:
    """Detect source file mutations by comparing current state to snapshot.

    Returns dict of {file_path: "MODIFIED" or "CREATED"}.
    """
    mutations: dict[str, str] = {}
    after = snapshot_source_files()

    for file_path, before_sha in before.items():
        after_sha = after.get(file_path, "")
        if after_sha and after_sha != before_sha:
            mutations[file_path] = "MODIFIED"

    # Detect new untracked .py files
    try:
        import subprocess
        result = subprocess.run(
            ["git", "status", "--porcelain", "--", "*.py"],
            capture_output=True, text=True, timeout=10,
            cwd=_find_repo_root(),
        )
        for line in result.stdout.strip().split("\n"):
            if line.startswith("??") and line.endswith(".py"):
                f = line[3:].strip()
                if f not in mutations:
                    mutations[f] = "CREATED"
    except Exception:
        pass

    return mutations


def record_mutation_snapshot() -> None:
    """Record mutation snapshot before execute_code runs."""
    _MUTATION_SNAPSHOT.clear()
    _MUTATION_SNAPSHOT.update(snapshot_source_files())


def check_mutations() -> dict:
    """Check if any source files mutated since last snapshot.

    Returns dict with:
        - mutated: bool
        - mutations: dict of {file_path: status}
        - has_unauthorized: bool (always True if mutations found without Codex gate)
    """
    mutations = detect_mutations(_MUTATION_SNAPSHOT)
    return {
        "mutated": len(mutations) > 0,
        "mutations": mutations,
        "has_unauthorized": len(mutations) > 0,
    }

"""Codex Default Planner Gate — high-risk write/patch enforcement.

Contract matches test suite exactly.
P0-B: No DIRECT fallback for high-risk files.
P0-B: Stale Codex verdict cannot cross task boundary.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ── Constants ────────────────────────────────────────────────────────────

CODEX_LESSONS_DIR = Path.home() / ".hermes" / "codex_lessons"
CODEX_REVIEWS_DIR = Path.home() / ".hermes" / "codex_reviews"

# ── Execution Status enum ────────────────────────────────────────────────


class FlashExecutionStatus(Enum):
    ALLOWED_ACCEPT = auto()
    ALLOWED_SMALL_GAP = auto()
    ALLOWED_CACHED = auto()
    BLOCKED_NO_VERDICT = auto()
    BLOCKED_REJECT = auto()
    BLOCKED_CODEX_FAILED = auto()
    BLOCKED_UNKNOWN_VERDICT = auto()
    CODEX_NOT_AVAILABLE = auto()


# ── FlashObedienceContract ───────────────────────────────────────────────


@dataclass
class FlashObedienceContract:
    codex_verdict: str = ""
    approved_files: list[str] = field(default_factory=list)
    is_high_risk: bool = False
    has_codex_verdict: bool = False
    do_not_touch: str = ""
    deviations: list[str] = field(default_factory=list)

    def approves_file(self, path: str) -> bool:
        """Check if a file is in the approved list."""
        if not self.has_codex_verdict:
            return False
        norm_path = path.replace("\\", "/")
        for approved in self.approved_files:
            if approved in norm_path or norm_path.endswith(approved):
                return True
        return False

    def is_dangerous_deviation(self, action: str, detail: str) -> bool:
        """Check if an action is a dangerous deviation from scope."""
        if not self.has_codex_verdict:
            self.deviations.append(f"{action}:{detail}")
            return True
        if self.codex_verdict == "REJECT" or self.codex_verdict.startswith("REJECT"):
            self.deviations.append(f"{action}:{detail}")
            return True
        # Check do_not_touch
        if self.do_not_touch:
            protected = [p.strip() for p in self.do_not_touch.split(",")]
            for p in protected:
                if p and (p in detail or detail.endswith(p)):
                    self.deviations.append(f"{action}:{detail} (do-not-touch: {p})")
                    return True
        # Check approved files for SMALL_GAP
        if self.codex_verdict and "SMALL_GAP" in self.codex_verdict.upper():
            if not self.approves_file(detail):
                self.deviations.append(f"{action}:{detail} (not in approved files)")
                return True
        return False

    def to_dict(self) -> dict:
        return {
            "codex_verdict": self.codex_verdict,
            "is_high_risk": self.is_high_risk,
            "has_codex_verdict": self.has_codex_verdict,
            "approved_files": list(self.approved_files),
            "do_not_touch": self.do_not_touch,
            "deviations": list(self.deviations),
        }


# ── TaskPackage ──────────────────────────────────────────────────────────


_HIGH_RISK_FILE_PATTERNS = [
    "codex_layer/", "agent/", "hermes_cli/", "tools/", "gateway/",
    "model_tools.py", "run_agent.py", "cli.py", "batch_runner.py",
]
_HIGH_RISK_TASK_TYPES = {"control-plane", "safety"}
_LOW_RISK_FILE_PATTERNS = {".md", "docs/", "tests/", "test_"}


@dataclass
class TaskPackage:
    task_summary: str = ""
    files_touched: list[str] = field(default_factory=list)
    proposed_diff: str = ""
    protected_paths: list[str] = field(default_factory=list)
    acceptance_matrix: str = ""
    dirty_tree_summary: str = ""
    task_type: str = "unknown"

    def is_high_risk(self) -> bool:
        """Check if this task package is high-risk."""
        # Check task type
        if self.task_type in _HIGH_RISK_TASK_TYPES:
            return True
        # Check files touched
        for f in self.files_touched:
            if is_high_risk_file(f):
                return True
        # Check acceptance matrix for VERIFIED
        if "VERIFIED" in self.acceptance_matrix:
            return True
        return False


# ── CodexDefaultPlannerResult ────────────────────────────────────────────


@dataclass
class CodexDefaultPlannerResult:
    flash_allowed: bool = False
    verdict: Optional[str] = None
    status: FlashExecutionStatus = FlashExecutionStatus.BLOCKED_NO_VERDICT
    reason: str = ""
    report: Optional[Any] = None
    artifact_path: Optional[str] = None
    error: str = ""


# ── Public helpers ───────────────────────────────────────────────────────


def is_high_risk_file(file_path: str) -> bool:
    """Check if a file path matches high-risk patterns.

    Pattern-matched, not LLM-decided. Case-insensitive.
    """
    norm_path = file_path.replace("\\", "/").lower()
    # Low-risk patterns take priority
    for pattern in _LOW_RISK_FILE_PATTERNS:
        if pattern in norm_path:
            return False
    # High-risk patterns
    for pattern in _HIGH_RISK_FILE_PATTERNS:
        if pattern.lower() in norm_path:
            return True
    return False


def is_high_risk_situation(context: Optional[dict]) -> bool:
    """Determine if a context dictionary indicates high-risk work.

    Checks for patterns like repeated PARTIAL reports, DENY actions,
    or stale/dirty tree mismatch.
    """
    if not context:
        return False
    # Check for 2+ consecutive PARTIAL reports
    history = context.get("history", [])
    if isinstance(history, list):
        partial_count = sum(
            1 for h in history if isinstance(h, dict) and h.get("status") == "PARTIAL"
        )
        if partial_count >= 2:
            return True
    # Check for DENY or stale actions
    action = context.get("action", "")
    if not isinstance(action, str):
        action = str(action) if action else ""
    if "DENY" in action or "stale" in action.lower():
        return True
    return False


# ── Thread-local gate state ──────────────────────────────────────────────

_codex_tls = threading.local()


def _codex_gate_state() -> dict:
    """Get the thread-local Codex gate state."""
    if not hasattr(_codex_tls, "_codex_gate_data"):
        _codex_tls._codex_gate_data = {
            "current_verdict": None,
            "contract": None,
            "verdict_timestamp": 0.0,
        }
    return _codex_tls._codex_gate_data


def reset_codex_gate_state() -> None:
    """Reset Codex gate state at task boundary."""
    state = _codex_gate_state()
    state["current_verdict"] = None
    state["contract"] = None
    state["verdict_timestamp"] = 0.0


# ── Default Planner Gate ────────────────────────────────────────────────


def run_default_planner_gate(
    task: TaskPackage,
    workdir: str = "",
) -> CodexDefaultPlannerResult:
    """Run the Codex default planner gate.

    For low-risk tasks, returns ACCEPT immediately without Codex review.
    For high-risk tasks, invokes Codex PRESHIM review.

    Returns CodexDefaultPlannerResult with enforcement decision.
    """
    from codex_layer.codex_reviewer import (
        CodexBackend,
        CodexReviewReport,
        VERDICT_ACCEPT,
        VERDICT_SMALL_GAP,
        VERDICT_REJECT,
    )

    # Low-risk: passthrough without Codex
    if not task.is_high_risk():
        return CodexDefaultPlannerResult(
            flash_allowed=True,
            verdict=VERDICT_ACCEPT,
            status=FlashExecutionStatus.ALLOWED_ACCEPT,
            reason="Low-risk task — no Codex review needed",
        )

    # High-risk: invoke Codex review
    try:
        # Use PRESHIM backend for high-risk tasks
        review_report = run_codex_review(
            task,
            preferred_backend=CodexBackend.PRESHIM,
            is_high_risk=True,
        )
    except Exception as exc:
        return CodexDefaultPlannerResult(
            flash_allowed=False,
            verdict=VERDICT_REJECT,
            status=FlashExecutionStatus.BLOCKED_CODEX_FAILED,
            reason=f"Codex review invocation failed: {exc}",
            error=str(exc),
        )

    # Save review artifact
    artifact_path = None
    try:
        artifact_path = save_review_artifact(task, review_report)
    except Exception:
        pass

    # Extract and save lesson
    lesson_path = None
    try:
        from codex_layer.codex_reviewer import CodexReviewRequest

        request = CodexReviewRequest(
            task=task.task_summary,
            files=task.files_touched,
            timeout=300,
            preferred_backend=CodexBackend.PRESHIM,
        )
        lesson_path = extract_and_save_lesson(review_report, request, task_type=task.task_type)
    except Exception:
        pass

    # Evaluate verdict
    verdict = review_report.verdict
    exit_code = review_report.exit_code

    # Empty output handling
    if exit_code != 0 and not review_report.raw_output.strip():
        return CodexDefaultPlannerResult(
            flash_allowed=False,
            verdict=VERDICT_REJECT,
            status=FlashExecutionStatus.BLOCKED_CODEX_FAILED,
            reason=f"CODEX_PRESHIM_EMPTY_OUTPUT: raw_output_len={len(review_report.raw_output)}",
            report=review_report,
            artifact_path=str(artifact_path) if artifact_path else None,
        )

    # Failure/timeout
    if exit_code != 0:
        return CodexDefaultPlannerResult(
            flash_allowed=False,
            verdict=VERDICT_REJECT,
            status=FlashExecutionStatus.BLOCKED_CODEX_FAILED,
            reason=f"Codex review failed: exit={exit_code}, error={review_report.error}",
            report=review_report,
            artifact_path=str(artifact_path) if artifact_path else None,
        )

    # Parse verdict
    if verdict in (VERDICT_ACCEPT, "ACCEPT"):
        return CodexDefaultPlannerResult(
            flash_allowed=True,
            verdict=VERDICT_ACCEPT,
            status=FlashExecutionStatus.ALLOWED_ACCEPT,
            reason="Codex ACCEPT — probes/tests only",
            report=review_report,
            artifact_path=str(artifact_path) if artifact_path else None,
        )

    if verdict in (VERDICT_SMALL_GAP, "SMALL_GAP"):
        return CodexDefaultPlannerResult(
            flash_allowed=True,
            verdict=VERDICT_SMALL_GAP,
            status=FlashExecutionStatus.ALLOWED_SMALL_GAP,
            reason="Codex SMALL_GAP — approved files only",
            report=review_report,
            artifact_path=str(artifact_path) if artifact_path else None,
        )

    if verdict in (VERDICT_REJECT, "REJECT") or "REJECT" in str(verdict).upper():
        return CodexDefaultPlannerResult(
            flash_allowed=False,
            verdict=VERDICT_REJECT,
            status=FlashExecutionStatus.BLOCKED_REJECT,
            reason=f"Codex REJECT: {review_report.root_cause or review_report.error or 'No reason'}",
            report=review_report,
            artifact_path=str(artifact_path) if artifact_path else None,
        )

    # Unknown verdict
    return CodexDefaultPlannerResult(
        flash_allowed=False,
        verdict=str(verdict) if verdict else None,
        status=FlashExecutionStatus.BLOCKED_UNKNOWN_VERDICT,
        reason=f"Unknown Codex verdict: {verdict}",
        report=review_report,
        artifact_path=str(artifact_path) if artifact_path else None,
    )


# ── Codex review stub ───────────────────────────────────────────────────


def run_codex_review(
    task: TaskPackage,
    preferred_backend: Any = None,
    is_high_risk: bool = False,
) -> Any:
    """Run a Codex review for the given task.

    This is the integration point with the actual Codex reviewer.
    Test mocks override this function.

    Returns CodexReviewReport.
    """
    from codex_layer.codex_reviewer import (
        CodexBackend,
        CodexReviewReport,
        CodexReviewRequest,
        review_code_changes,
    )

    prompt = f"Review task: {task.task_summary}\n"
    prompt += f"Files: {', '.join(task.files_touched)}\n"
    if task.proposed_diff:
        prompt += f"Diff: {task.proposed_diff[:500]}\n"

    request = CodexReviewRequest(
        task=task.task_summary,
        files=task.files_touched,
        timeout=300,
        preferred_backend=preferred_backend or CodexBackend.PRESHIM,
    )

    try:
        report = review_code_changes(prompt, workdir=os.getcwd(), timeout=300, use_preshim=True)
        return report
    except Exception as exc:
        return CodexReviewReport(
            verdict="REJECT",
            exit_code=-1,
            backend="preshim",
            error=f"CODEX_REVIEW_FAILED: {exc}",
        )


# ── Artifact saving ─────────────────────────────────────────────────────


def save_review_artifact(task: TaskPackage, report: Any) -> Path:
    """Save a Codex review artifact to disk.

    Returns path to saved artifact.
    """
    import datetime

    CODEX_REVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = task.task_summary.lower().replace(" ", "_")[:40]
    path = CODEX_REVIEWS_DIR / f"{ts}-{slug}.md"
    content = (
        f"# Codex Review: {task.task_summary}\n\n"
        f"**Verdict:** {report.verdict if hasattr(report, 'verdict') else 'N/A'}\n"
        f"**Backend:** {report.backend if hasattr(report, 'backend') else 'N/A'}\n"
        f"**Files:** {', '.join(task.files_touched)}\n"
    )
    path.write_text(content, encoding="utf-8")
    return path


def build_flash_obedience_contract(
    gate_result: CodexDefaultPlannerResult,
    task: TaskPackage,
) -> FlashObedienceContract:
    """Build a FlashObedienceContract from a gate result and task."""
    # has_codex_verdict is True only if we got a real ACCEPT/SMALL_GAP with exit_code=0
    has_real_verdict = (
        gate_result.verdict is not None
        and gate_result.report is not None
        and hasattr(gate_result.report, "exit_code")
        and gate_result.report.exit_code == 0
        and str(gate_result.verdict) in ("ACCEPT", "SMALL_GAP", "ACCEPT_CURRENT_PATCH_RUN_LIVE_PROBES")
    )
    contract = FlashObedienceContract(
        codex_verdict=gate_result.verdict or "",
        is_high_risk=task.is_high_risk(),
        has_codex_verdict=has_real_verdict,
    )
    if gate_result.report:
        report = gate_result.report
        if hasattr(report, "executor_instructions") and report.executor_instructions:
            if isinstance(report.executor_instructions, list):
                pass
            else:
                contract.do_not_touch = getattr(report, "do_not_touch", "")
        contract.do_not_touch = getattr(report, "do_not_touch", "")
    if task.files_touched and gate_result.verdict in ("ACCEPT", "SMALL_GAP", "ACCEPT_CURRENT_PATCH_RUN_LIVE_PROBES"):
        contract.approved_files = list(task.files_touched)
    return contract


def check_flash_obedience(
    contract: FlashObedienceContract,
    action: str,
    detail: str,
) -> bool:
    """Check if an action is permitted by the obedience contract."""
    # REJECT verdict blocks everything
    if contract.codex_verdict and "REJECT" in contract.codex_verdict.upper():
        contract.deviations.append(f"{action}:{detail}")
        return False
    # ACCEPT allows probes/tests
    if contract.codex_verdict and "ACCEPT" in contract.codex_verdict.upper():
        # Check do_not_touch violations
        if contract.do_not_touch:
            protected = [p.strip() for p in contract.do_not_touch.split(",")]
            for p in protected:
                if p and p in detail:
                    contract.deviations.append(f"{action}:{detail}")
                    return False
        return True
    # SMALL_GAP: only approved files
    if contract.codex_verdict and "SMALL_GAP" in contract.codex_verdict.upper():
        if not contract.approves_file(detail):
            contract.deviations.append(f"{action}:{detail}")
            return False
        return True
    # No valid verdict: blocked
    contract.deviations.append(f"{action}:{detail}")
    return False


def dry_run_default_planner() -> dict:
    """Dry-run of the default planner gate (no actual Codex call).

    Returns capabilities dict.
    """
    return {
        "gate_loaded": True,
        "high_risk_file_patterns": list(_HIGH_RISK_FILE_PATTERNS),
        "high_risk_task_patterns": list(_HIGH_RISK_TASK_TYPES),
        "lessons_dir": str(CODEX_LESSONS_DIR),
        "reviews_dir": str(CODEX_REVIEWS_DIR),
    }


def extract_and_save_lesson(
    report: Any,
    request: Any,
    task_type: str = "",
) -> Path:
    """Extract a compact lesson from a Codex review and save to disk.

    Args:
        report: CodexReviewReport with verdict and analysis.
        request: CodexReviewRequest with task metadata.
        task_type: String classification of the task.

    Returns path to saved lesson file.

    The lesson is compact (no raw transcript) and contains:
    - verdict, root cause, future trigger rule
    - task type classification
    """
    import datetime

    verdict = report.verdict if hasattr(report, "verdict") else "UNKNOWN"
    root_cause = report.root_cause if hasattr(report, "root_cause") else ""
    task_name = getattr(request, "task", str(request)) if request else "unknown"
    files = getattr(request, "files", []) if request else []

    CODEX_LESSONS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = task_name.lower().replace(" ", "_")[:40]
    path = CODEX_LESSONS_DIR / f"{ts}-{slug}.json"

    lesson = {
        "verdict": verdict,
        "task_type": task_type,
        "files": files,
        "accepted_root_cause": root_cause,
        "future_trigger_rule": "",
        "executor_instruction_summary": "",
        "verifier_requirement": "",
        "repeated_known_mistake": False,
    }

    path.write_text(json.dumps(lesson, indent=2), encoding="utf-8")
    return path

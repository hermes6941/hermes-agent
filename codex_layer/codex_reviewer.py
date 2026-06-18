"""Codex Reviewer — PRESHIM and DIRECT review backends.

BOOTSTRAP_EXCEPTION_PRESHIM_FIX: Separates _model_output accumulator from
report.raw_output so diagnostic/notification text does not cause premature
drain loop exit.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

VERSION = "0.1.0"

# ── Backend enum ─────────────────────────────────────────────────────────


class CodexBackend(Enum):
    PRESHIM = auto()
    DIRECT = auto()
    UNKNOWN = auto()


# ── Request dataclass ────────────────────────────────────────────────────


@dataclass
class CodexReviewRequest:
    task: str = ""
    files: list[str] = field(default_factory=list)
    timeout: int = 300
    preferred_backend: CodexBackend = CodexBackend.PRESHIM
    workdir: str = ""
    diff: str = ""
    constraints: list[str] = field(default_factory=list)

    def to_prompt(self) -> str:
        """Build a review prompt from this request."""
        parts = ["READ-ONLY REVIEW ONLY — DO NOT MODIFY ANY FILES"]
        parts.append("")
        parts.append(f"Task: {self.task}")
        if self.files:
            parts.append(f"Files: {', '.join(self.files)}")
        if self.diff:
            parts.append(f"Diff:\n{self.diff}")
        if self.constraints:
            parts.append("Constraints:")
            for c in self.constraints:
                parts.append(f"- {c}")
        parts.append("")
        parts.append("Protected systems: Cortex, Rootlyze, VPS, production, Docker")
        parts.append("")
        parts.append("EXECUTOR_INSTRUCTIONS_FOR_HERMES_FLASH:")
        parts.append("1. Run probes/tests only unless PATCH_SMALL_GAP_FIRST")
        parts.append("")
        parts.append(f"FINAL_VERDICT: {VERDICT_ACCEPT} / {VERDICT_SMALL_GAP} / {VERDICT_REJECT}")
        return "\n".join(parts)


# ── Verdict constants ────────────────────────────────────────────────────

VERDICT_ACCEPT = "ACCEPT"
VERDICT_SMALL_GAP = "SMALL_GAP"
VERDICT_REJECT = "REJECT"
VERDICT_FAILED = "CODEX_FAILED"
VERDICT_EMPTY = "CODEX_PRESHIM_EMPTY_OUTPUT"

VALID_VERDICTS = {VERDICT_ACCEPT, VERDICT_SMALL_GAP, VERDICT_REJECT}


# ── Report dataclass ─────────────────────────────────────────────────────


@dataclass
class CodexReviewReport:
    verdict: str = VERDICT_FAILED
    exit_code: int = -1
    backend: str = "unknown"
    error: str = ""
    raw_output: str = ""
    root_cause: str = ""
    patch_correctness: str = ""
    missing_tests: str = ""
    acceptance_matrix: str = ""
    do_not_touch: str = ""
    executor_instructions: str = ""
    exec_instructions: list[str] = field(default_factory=list)
    test_requirements: list[str] = field(default_factory=list)
    live_proof_requirements: list[str] = field(default_factory=list)
    parsed_verdict: Optional[str] = None
    parsed_approve_message: str = ""
    parsed_reject_reason: str = ""
    is_high_risk: bool = False

    @property
    def is_valid_verdict(self) -> bool:
        return self.verdict in VALID_VERDICTS


# ── Internal helpers ─────────────────────────────────────────────────────


def _normalize_verdict(text: str) -> str:
    """Normalize a verdict string to canonical form."""
    if not text:
        return ""
    text = text.strip()
    lower = text.lower()
    # Exact matches first
    if lower == VERDICT_ACCEPT.lower():
        return VERDICT_ACCEPT
    if lower == VERDICT_SMALL_GAP.lower():
        return VERDICT_SMALL_GAP
    if lower == VERDICT_REJECT.lower():
        return VERDICT_REJECT
    # Known non-canonical forms — check BEFORE prefix checks
    if lower in ("accept_current_patch_run_live_probes",):
        return VERDICT_ACCEPT
    # Prefix matches (e.g., ACCEPT_CURRENT -> stays ACCEPT_CURRENT)
    if lower.startswith("accept_"):
        return text  # Keep original prefix form
    if lower.startswith("small_gap_"):
        return text
    if lower.startswith("reject_"):
        return text
    # Embedded in longer text (but only if not a prefix variant)
    for v in (VERDICT_ACCEPT, VERDICT_SMALL_GAP, VERDICT_REJECT):
        if v.lower() in lower:
            # Only extract if the full word is present, not just a prefix
            # e.g., "ACCEPT_CURRENT" has ACCEPT as prefix, keep as-is
            if lower.strip() == v.lower() or f" {v.lower()} " in f" {lower} ":
                return v
            if lower.strip() == v.lower():
                return v
    # Known non-canonical forms
    if lower == "accept_current_patch_run_live_probes":
        return VERDICT_ACCEPT
    return text


def _extract_sections(text: str) -> dict[str, str]:
    """Extract structured sections from Codex output text."""
    sections: dict[str, str] = {}
    if not text:
        return sections
    current_section = None
    current_lines: list[str] = []
    section_pattern = re.compile(r"^([A-Z][A-Z_]+)\s*:\s*(.*?)$", re.MULTILINE)
    
    # First pass: find all section headers
    lines = text.split("\n")
    for i, line in enumerate(lines):
        match = section_pattern.match(line)
        if match:
            # Save previous section
            if current_section is not None:
                value = "\n".join(current_lines).strip()
                if value:
                    sections[current_section] = value
            current_section = match.group(1)
            inline_content = match.group(2).strip()
            current_lines = [inline_content] if inline_content else []
        elif current_section is not None:
            # Check if this line starts a new section without our current match
            # Only add if line doesn't look like a section header
            is_section_header = bool(re.match(r"^[A-Z][A-Z_]+\s*:", line))
            if not is_section_header:
                current_lines.append(line)
            elif is_section_header and current_lines:
                # A new section starts - save old one
                value = "\n".join(current_lines).strip()
                if value:
                    sections[current_section] = value
                current_section = line.split(":")[0].strip()
                inline_content = line.split(":", 1)[1].strip()
                current_lines = [inline_content] if inline_content else []
    
    # Save last section
    if current_section is not None:
        value = "\n".join(current_lines).strip()
        if value:
            sections[current_section] = value
    
    return sections


def _make_task_slug(task_str: str) -> str:
    """Create a filesystem-safe slug from a task string."""
    slug = re.sub(r"[^a-zA-Z0-9\s_-]", "", task_str)
    slug = slug.strip().replace(" ", "_").lower()
    if len(slug) > 48:
        slug = slug[:48]
    return slug or "task"


def _artifact_path(slug: str) -> Path:
    """Get the artifact path for a slug."""
    reviews_dir = Path.home() / ".hermes" / "codex_reviews"
    reviews_dir.mkdir(parents=True, exist_ok=True)
    return reviews_dir / f"{slug}.md"


# ── Backend detection ────────────────────────────────────────────────────


def detect_codex_cli() -> tuple[bool, str]:
    """Detect if Codex CLI is available. Returns (ok, path_or_message)."""
    which = shutil.which("codex")
    if which:
        return True, which
    for candidate in ["/usr/local/bin/codex", "/usr/bin/codex", os.path.expanduser("~/.local/bin/codex")]:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return True, candidate
    return False, "Codex CLI not found"


def detect_preshim() -> tuple[bool, str]:
    """Detect if PRESHIM (CodexAppServerClient) is available."""
    try:
        from agent.transports.codex_app_server import CodexAppServerClient
        return True, "CodexAppServerClient available"
    except ImportError:
        return False, "CodexAppServerClient not available"


def detect_backend() -> CodexBackend:
    """Detect which backend is available. PRESHIM preferred."""
    ok, _ = detect_preshim()
    if ok:
        return CodexBackend.PRESHIM
    ok2, _ = detect_codex_cli()
    if ok2:
        return CodexBackend.DIRECT
    return CodexBackend.UNKNOWN


def dry_run_capabilities() -> dict:
    """Return dict of available capabilities."""
    preshim_ok, _ = detect_preshim()
    cli_ok, cli_path = detect_codex_cli()
    backend = detect_backend()
    return {
        "preshim_available": preshim_ok,
        "cli_available": cli_ok,
        "cli_path": cli_path if cli_ok else "",
        "backend": backend.name,
    }


def requires_codex_review(file_path: str, history: Optional[list] = None) -> bool:
    """Check if a file path or history requires Codex review.

    Returns True if the file is a control-plane file or if
    the history has 2+ consecutive PARTIAL reports.
    """
    # Check for control-plane file patterns (narrower than full is_high_risk_file)
    norm_path = file_path.replace("\\", "/")
    if norm_path.startswith("codex_layer/") or norm_path in (
        "model_tools.py", "run_agent.py", "cli.py", "batch_runner.py"
    ):
        return True
    # Check history for 2+ PARTIAL reports
    if history:
        partial_count = sum(
            1 for h in history if isinstance(h, dict) and h.get("status") == "PARTIAL"
        )
        if partial_count >= 2:
            return True
    return False


# ── PRESHIM Backend ─────────────────────────────────────────────────────


def _run_review_via_preshim(
    prompt_text: str,
    workdir: str,
    timeout: int,
) -> CodexReviewReport:
    """Run a review through the CodexAppServerClient multi-thread pre-shim.

    Uses the response lifecycle contract to determine success:
    - ``RESPONSE_COMPLETE_NO_TURN_TERMINAL`` and ``TURN_COMPLETED`` are both
      accepted as usable Codex planner response paths.
    - ``TURN_COMPLETED`` (turn/completed with full terminalization) is the
      classic success.
    - ``RESPONSE_COMPLETE_NO_TURN_TERMINAL`` (model responded via delta +
      response item completed, but no terminal event) is accepted as a valid
      planner/reviewer response for Codex v0.130.0.
    """
    from agent.transports.codex_app_server import (
        CodexAppServerClient,
        CodexAppServerError,
        classify_response_lifecycle,
        CodexResponseLifecycle,
    )

    report = CodexReviewReport(verdict=VERDICT_REJECT, exit_code=-1, backend="preshim")
    _model_output = ""
    _all_notifications: list[dict] = []

    try:
        _review_home = str(Path(__file__).resolve().parent.parent / ".codex-review")
        if os.path.isdir(_review_home):
            _env = dict(os.environ)
            if "DEEPSEEK_API_KEY" not in _env:
                _auth_path = os.path.join(_review_home, "auth.json")
                if os.path.isfile(_auth_path):
                    try:
                        with open(_auth_path) as _af:
                            _auth_data = json.load(_af)
                        _key = _auth_data.get("OPENAI_API_KEY", "")
                        if _key:
                            _env["DEEPSEEK_API_KEY"] = _key
                    except Exception:
                        pass
            client = CodexAppServerClient(
                codex_bin="codex",
                codex_home=_review_home,
                extra_args=None,
                env=_env,
            )
        else:
            client = CodexAppServerClient(codex_bin="codex", extra_args=None)
        client.initialize()

        try:
            thread_result = client.request("thread/start", {"cwd": workdir}, timeout=15)
        except (CodexAppServerError, TimeoutError) as exc:
            client.close()
            report.error = f"Pre-shim thread/start failed: {exc}"
            return report

        thread_id = thread_result.get("thread", {}).get("id") or thread_result.get("id", "unknown")
        report.raw_output = ""

        try:
            turn_result = client.request(
                "turn/start",
                {
                    "threadId": thread_id,
                    "input": [{"type": "text", "text": prompt_text}],
                },
                timeout=timeout,
            )
        except (CodexAppServerError, TimeoutError) as exc:
            client.close()
            report.error = f"Pre-shim turn/start failed: {exc}"
            return report

        collected = [str(turn_result)]
        deadline = time.monotonic() + timeout
        response_ready = False
        while time.monotonic() < deadline and not response_ready:
            try:
                notif = client.take_notification(timeout=2.0)
            except Exception:
                break
            if notif is None:
                # Check lifecycle even during no-notif periods; timeout
                # loop below handles the deadline.
                continue
            collected.append(json.dumps(notif, default=str))
            _all_notifications.append(notif)

            method = notif.get("method", "")
            params = notif.get("params", {})

            # Accumulate model output from delta events.
            if method == "item/agentMessage/delta":
                delta = params.get("delta", "")
                if isinstance(delta, str):
                    _model_output += delta

            # Also capture output from turn/completed if it arrives.
            if method == "turn/completed":
                msg = params.get("message", {}) or notif.get("message", {})
                if isinstance(msg, dict):
                    content_blocks = msg.get("content", [])
                    if isinstance(content_blocks, list):
                        texts = [
                            b.get("text", "") for b in content_blocks
                            if isinstance(b, dict) and b.get("type") == "output_text"
                        ]
                        if texts:
                            _model_output = "\n".join(texts)
                    elif isinstance(content_blocks, str):
                        _model_output = content_blocks

            # Use lifecycle classifier to determine if we can stop.
            if _all_notifications:
                life = classify_response_lifecycle(
                    _all_notifications,
                    transport_ready=True,
                )
                if life.classification in (
                    "RESPONSE_COMPLETE_NO_TURN_TERMINAL",
                    "TURN_COMPLETED",
                ):
                    response_ready = True

        client.close()

        # Final classification for report.
        if _all_notifications:
            life = classify_response_lifecycle(
                _all_notifications,
                transport_ready=True,
            )
            report.raw_output = _model_output
            report.exit_code = 0

            if life.classification == "TURN_COMPLETED":
                report.verdict = VERDICT_ACCEPT
                report.raw_output = (
                    f"CODEX_PLANNER_RESPONSE_COMPLETE\n"
                    f"CODEX_TURN_TERMINALIZATION_OBSERVED\n"
                    f"{_model_output}"
                )
            elif life.classification == "RESPONSE_COMPLETE_NO_TURN_TERMINAL":
                report.verdict = VERDICT_ACCEPT
                report.raw_output = (
                    f"CODEX_PLANNER_RESPONSE_COMPLETE\n"
                    f"CODEX_TURN_TERMINALIZATION_MISSING\n"
                    f"{_model_output}"
                )
            else:
                report.verdict = VERDICT_FAILED
                report.raw_output = f"CODEX_PLANNER_RESPONSE_INCOMPLETE:{life.classification}:{_model_output}"
        else:
            report.raw_output = _model_output

    except ImportError as exc:
        report.error = f"Pre-shim import failed: {exc}. Use DIRECT backend."
        return report
    except Exception as exc:
        report.error = f"Pre-shim invocation failed: {exc}"
        return report

    return report


# ── DIRECT Backend ──────────────────────────────────────────────────────


def _run_review_via_direct(
    prompt_text: str,
    workdir: str,
    timeout: int,
) -> CodexReviewReport:
    """Run a review via direct Codex CLI invocation."""
    report = CodexReviewReport(verdict=VERDICT_REJECT, exit_code=-1, backend="direct")
    _review_home = str(Path(__file__).resolve().parent.parent / ".codex-review")
    try:
        result = subprocess.run(
            ["codex", "review"],
            input=prompt_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=workdir,
            env={**os.environ, "CODEX_HOME": _review_home} if os.path.isdir(_review_home) else None,
        )
        report.raw_output = result.stdout + result.stderr
        report.exit_code = result.returncode
    except subprocess.TimeoutExpired:
        report.error = f"DIRECT review timed out after {timeout}s"
    except FileNotFoundError:
        report.error = "codex CLI not found in PATH"
    except Exception as exc:
        report.error = f"DIRECT review failed: {exc}"

    return report


# ── Output parser ────────────────────────────────────────────────────────


def _parse_codex_output(output: str, exit_code: int, error: str) -> CodexReviewReport:
    """Parse Codex output text into a structured report."""
    report = CodexReviewReport(
        verdict=VERDICT_REJECT,
        exit_code=exit_code,
        backend="parser",
        raw_output=output,
        error=error,
    )

    if not output.strip():
        if exit_code != 0:
            report.error = (error or "process error") + f" (exited with code {exit_code})"
        else:
            report.error = (error or "Empty output") + " (no stdout)"
        return report

    # Extract sections
    sections = _extract_sections(output)

    # Parse verdict
    verdict_raw = sections.get("FINAL_VERDICT", "")
    report.parsed_verdict = _normalize_verdict(verdict_raw)
    if report.parsed_verdict in VALID_VERDICTS:
        report.verdict = report.parsed_verdict

    # Extract structured fields
    report.root_cause = sections.get("ROOT_CAUSE_ASSESSMENT", "")
    report.patch_correctness = sections.get("PATCH_CORRECTNESS", "")
    report.missing_tests = sections.get("MISSING_TESTS", "")
    report.acceptance_matrix = sections.get("ACCEPTANCE_MATRIX", "")
    report.do_not_touch = sections.get("DO_NOT_TOUCH", "")
    report.executor_instructions = sections.get("EXECUTOR_INSTRUCTIONS_FOR_HERMES_FLASH", "")

    # Parse executor instructions into list
    if report.executor_instructions:
        report.exec_instructions = [
            line.strip() for line in report.executor_instructions.split("\n")
            if line.strip()
        ]

    return report


# ── Review execution ─────────────────────────────────────────────────────


def run_codex_review(
    request: CodexReviewRequest,
    is_high_risk: bool = False,
    workdir: str = "",
) -> CodexReviewReport:
    """Run a Codex review using the appropriate backend.

    Args:
        request: CodexReviewRequest with task, files, timeout, preferred_backend.
        is_high_risk: If True, never falls back to DIRECT.
        workdir: Working directory for the review.

    Returns:
        CodexReviewReport with parsed results.
    """
    prompt = request.to_prompt()
    workdir = workdir or request.workdir or os.getcwd()

    # Determine backend: check availability first, then preferred
    detected_backend = detect_backend()
    if detected_backend == CodexBackend.UNKNOWN:
        # No backend available — return clear error
        cli_ok, _ = detect_codex_cli()
        if not cli_ok:
            return CodexReviewReport(
                verdict=VERDICT_REJECT,
                exit_code=-1,
                backend="unknown",
                error="codex CLI not found. Install codex CLI or configure PRESHIM.",
            )
        return CodexReviewReport(
            verdict=VERDICT_REJECT,
            exit_code=-1,
            backend="unknown",
            error="No Codex backend available. Install codex CLI or configure PRESHIM.",
        )

    # Use detected backend if preferred is not available
    use_backend = request.preferred_backend
    if use_backend == CodexBackend.PRESHIM and detected_backend != CodexBackend.PRESHIM:
        use_backend = detected_backend

    if use_backend == CodexBackend.PRESHIM:
        try:
            report = _run_review_via_preshim(prompt, workdir, request.timeout)
            if report.exit_code == 0 or not is_high_risk:
                if report.exit_code != 0 and not is_high_risk:
                    logger.warning("PRESHIM failed, falling back to DIRECT")
                    report = _run_review_via_direct(prompt, workdir, request.timeout)
            elif is_high_risk and report.exit_code != 0:
                logger.warning("PRESHIM failed for high-risk task — no DIRECT fallback")
                report.error = f"CODEX_PRESHIM_INVOCATION_FAILED: {report.error}"
                return report
        except ImportError:
            logger.warning("PRESHIM not available, using DIRECT")
            report = _run_review_via_direct(prompt, workdir, request.timeout)
    else:
        report = _run_review_via_direct(prompt, workdir, request.timeout)

    # Parse output
    parsed = _parse_codex_output(report.raw_output, report.exit_code, report.error)
    parsed.backend = report.backend
    if not parsed.error and report.error:
        parsed.error = report.error
    if parsed.parsed_verdict:
        parsed.verdict = parsed.parsed_verdict

    return parsed


# ── Artifact saving ─────────────────────────────────────────────────────


def save_review_artifact(
    report: CodexReviewReport,
    request: CodexReviewRequest,
    task_slug: str = "",
) -> Path:
    """Save a Codex review artifact to disk under .hermes/codex_reviews/.

    Args:
        report: CodexReviewReport with verdict and fields.
        request: CodexReviewRequest with task metadata.
        task_slug: Optional short slug. Generated from request.task if empty.

    Returns:
        Path to saved artifact.
    """
    import datetime

    slug = task_slug or _make_task_slug(request.task)
    path = _artifact_path(slug)

    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    content = (
        f"# Codex Review: {request.task}\n\n"
        f"**Timestamp:** {timestamp}\n"
        f"**Verdict:** {report.verdict}\n"
        f"**Backend:** {report.backend}\n"
        f"**Files:** {', '.join(request.files)}\n\n"
    )
    if report.root_cause:
        content += f"## Root Cause\n\n{report.root_cause}\n\n"
    if report.executor_instructions:
        content += f"## Executor Instructions\n\n{report.executor_instructions}\n\n"
    content += f"## Raw Output\n\n```\n{report.raw_output[:2000]}\n```\n"

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


# ── Public API ──────────────────────────────────────────────────────────


def review_code_changes(
    prompt_text: str,
    workdir: str,
    timeout: int = 300,
    use_preshim: bool = True,
) -> CodexReviewReport:
    """Review code changes via Codex.

    Legacy interface. Prefer run_codex_review() with CodexReviewRequest.
    """
    if use_preshim:
        try:
            return _run_review_via_preshim(prompt_text, workdir, timeout)
        except ImportError:
            logger.warning("PRESHIM not available, falling back to DIRECT")
            return _run_review_via_direct(prompt_text, workdir, timeout)
        except Exception as exc:
            logger.error("PRESHIM failed: %s, falling back to DIRECT", exc)
            return _run_review_via_direct(prompt_text, workdir, timeout)
    else:
        return _run_review_via_direct(prompt_text, workdir, timeout)

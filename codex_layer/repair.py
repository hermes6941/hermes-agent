"""Repair orchestrator — context → prompt → LLM → diff → verify.

This is the thin top-level coordinator. The caller provides:
- repo_path (git repo to operate on)
- llm_fn (callable: prompt → str)
- whether to build repair brief (via brief_targets or auto_constraints)

No Hermes dependencies. No hardcoded paths. No benchmark artifact writes.
"""
import logging
from dataclasses import dataclass, field
from typing import Optional

from codex_layer.context import BugCase, RepairContext, build_context
from codex_layer.prompt import build_prompt
from codex_layer.diff_parser import parse_diff, validate_diff_syntax
from codex_layer.verify import verify_via_existing

logger = logging.getLogger(__name__)

# ── Configuration flags ──────────────────────────────────────────────────

REPAIR_BRIEF_V1 = True


@dataclass
class RepairResult:
    """Result of one repair attempt."""
    bug_id: str
    prompt: str = ""
    llm_output: str = ""
    patch_text: str = ""
    diff_valid: bool = False
    apply_ok: bool = False
    syntax_ok: bool = False
    test_result: str = ""
    patch_matches_human: Optional[bool] = None
    verify_verdict: str = ""
    error: str = ""
    runtime_seconds: float = 0.0
    model_used: str = ""


# ── Architecture context helper (optional) ───────────────────────────────


def _extract_architecture_context(bug_case: BugCase, repo_path: str) -> str:
    """Extract architecture context for multi-file bugs.

    Tries codex_layer.architecture first, falls back to agent.architecture_context.
    """
    try:
        from codex_layer.architecture import extract_architecture, format_architecture
    except ImportError:
        try:
            from agent.architecture_context import extract_architecture, format_architecture
        except ImportError:
            logger.debug("Architecture extraction not available")
            return ""

    try:
        from codex_layer.context import _run_git
        full_files = {}
        for fp in bug_case.source_files:
            raw = _run_git(f"git show {bug_case.parent_commit}:{fp}", repo_path)
            if raw and len(raw) < 2_000_000:
                full_files[fp] = raw
        if len(full_files) >= 2:
            arch = extract_architecture(full_files, target_functions=[])
            return format_architecture(arch, max_chars=4000)
    except Exception as e:
        logger.debug("Architecture extraction skipped: %s", e)
    return ""


def repair(
    bug_case: BugCase,
    repo_path: str = ".",
    llm_fn=None,
    model: str = "",
    *,
    brief_targets: set = None,
    auto_constraints: dict = None,
) -> RepairResult:
    """Run the full repair pipeline for a single bug case.

    Args:
        bug_case: Bug metadata (source_files, parent_commit, etc.).
        repo_path: Path to the git repository root.
        llm_fn: Optional callable that takes (prompt: str) -> str.
                Defaults to a basic CLI call (requires hermes CLI).
        model: Optional model name hint (passed to llm_fn if relevant).
        brief_targets: Optional set of bug IDs that should use repair brief.
        auto_constraints: Optional constraint dict for repair brief.

    Returns:
        RepairResult with prompt, output, patch, and verification status.
    """
    import time
    t_start = time.monotonic()
    result = RepairResult(bug_id=bug_case.bug_id)
    result.model_used = model or "default"

    try:
        # 1. Build context
        ctx = build_context(bug_case, repo_path=repo_path)
        if not ctx.files:
            result.error = "No source files could be read"
            result.runtime_seconds = time.monotonic() - t_start
            return result

        # 2. Build prompt
        arch_context = ""
        if len(bug_case.source_files) > 1:
            arch_context = _extract_architecture_context(bug_case, repo_path)

        repair_brief = ""
        if REPAIR_BRIEF_V1:
            try:
                from codex_layer.repair_brief import build_repair_brief
                repair_brief = build_repair_brief(
                    bug_case, repo_path=repo_path,
                    auto_constraints=auto_constraints,
                    brief_targets=brief_targets,
                )
            except Exception as e:
                logger.debug("Repair brief skipped: %s", e)

        result.prompt = build_prompt(bug_case, ctx, arch_context=arch_context,
                                     repair_brief=repair_brief)

        # 3. Call LLM
        if llm_fn is None:
            raise ValueError(
                "llm_fn is required. Provide a callable that takes (prompt: str) -> str.\n"
                "Example: result = repair(case, repo_path='/my/repo', llm_fn=my_llm)"
            )

        result.llm_output = llm_fn(result.prompt).strip()
        if not result.llm_output:
            result.error = "LLM returned empty output"
            result.runtime_seconds = time.monotonic() - t_start
            return result

        # 4. Parse diff
        result.patch_text = parse_diff(result.llm_output)
        if not result.patch_text or not validate_diff_syntax(result.patch_text):
            result.error = "No valid unified diff found in LLM output"
            result.diff_valid = False
            result.runtime_seconds = time.monotonic() - t_start
            return result
        result.diff_valid = True

        # 5. Verify
        v = verify_via_existing(
            patch_text=result.patch_text,
            test_command=bug_case.test_command,
            parent_commit=bug_case.parent_commit,
            source_files=bug_case.source_files,
        )
        result.verify_verdict = v.get("verdict", "UNKNOWN")
        result.apply_ok = v.get("detail", {}).get("apply", {}).get("exit", -1) == 0
        syntax = v.get("detail", {}).get("syntax_gate", {}).get("status", "")
        result.syntax_ok = syntax in ("PASSED", "SKIPPED")
        test = v.get("detail", {}).get("test", {})
        if test:
            passed = test.get("passed", 0)
            failed = test.get("failed", 0)
            result.test_result = f"{passed}p/{failed}f"

        result.runtime_seconds = round(time.monotonic() - t_start, 1)

    except Exception as e:
        result.error = f"Repair pipeline error: {e}"
        logger.exception("Repair pipeline failed for %s", bug_case.bug_id)

    return result

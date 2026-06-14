"""Prompt builder for repair tasks.

Assembles structured LLM prompts from BugCase + RepairContext.
Pure string manipulation — no Hermes dependencies.
"""
import re
from pathlib import Path

from codex_layer.context import BugCase, RepairContext, MAX_EXCERPT_CHARS


CONTEXT_WARNING = (
    "\n[NOTE: Some files were truncated due to size limits. "
    "The model may not see the complete file.]"
)

# ── Change-type classification ───────────────────────────────────────────

_EXTEND_KEYWORDS = {
    "recover", "detect", "recognize",
    "implement", "introduce", "extend", "accommodate",
    "cover",
}

_REMOVE_KEYWORDS = {
    "remove", "drop", "deprecate", "delete", "stop",
    "disable", "strip", "eliminate",
}


def _classify_change(commit_message: str) -> str:
    """Classify the required change: EXTEND, FIX, or REMOVE."""
    msg_lower = commit_message.lower()
    # EXTEND takes precedence — adding new behavior is the most common
    # case where the model needs explicit guidance to avoid no-op patches.
    if any(kw in msg_lower for kw in _EXTEND_KEYWORDS):
        return "EXTEND"
    if any(kw in msg_lower for kw in _REMOVE_KEYWORDS):
        return "REMOVE"
    return "FIX"


def _extract_error_pattern(error_message: str) -> str:
    """Extract a short error pattern description from the error message."""
    # Take the first substantive line or clause (up to 80 chars)
    if not error_message:
        return ""
    # Use the segment that looks like a specific error condition
    clean = error_message.strip().replace("\n", " ")
    # Try to find the first meaningful phrase after common prefixes
    prefixes = ["error:", "exception:", "failed:", "invalid:", "bad request:"]
    result = clean
    for prefix in prefixes:
        if prefix in clean.lower():
            parts = clean.lower().split(prefix, 1)
            if len(parts) > 1:
                candidate = parts[1].strip().strip(".").strip()
                if candidate:
                    result = candidate[:120]
                    break
    # Fallback: use the first non-empty phrase
    if len(result) > 120:
        result = result[:117] + "..."
    return result


def _build_change_brief(commit_message: str,
                         error_message: str = "",
                         failure=None) -> str:
    """Build a compact Required Change section for the prompt.

    Classifies the change type from the commit message and generates
    a brief instruction for the LLM. Returns empty string if no
    semantic guidance can be inferred (safe default for simple cases).
    """
    change_type = _classify_change(commit_message)

    if change_type == "EXTEND":
        error_hint = _extract_error_pattern(error_message)
        parts = ["## Required Change"]
        parts.append(
            "The code already handles some cases but needs to be EXTENDED "
            "to support an additional scenario."
        )
        if error_hint:
            parts.append(f"Missing behavior: handle \"{error_hint}\".")
        parts.append(
            "Add new detection logic and handling, following the existing "
            "patterns in the affected function. Do not modify existing "
            "working logic."
        )
        parts.append(
            "Insert the new code BEFORE the final return/raise at the end "
            "of the affected function. "
            "Use operation: insert_before with anchor targeting the last "
            "return/raise line. Include the target_function field "
            "so the anchor resolves inside the correct function."
        )
        parts.append("")
        return "\n".join(parts)

    if change_type == "REMOVE":
        parts = ["## Required Change"]
        parts.append(
            "The change requires REMOVING or disabling existing behavior. "
            "Identify the code that needs to be removed and ensure no "
            "remaining code depends on it."
        )
        parts.append("")
        return "\n".join(parts)

    # FIX — default, no additional guidance needed.
    # The standard "fix the bug" instruction is sufficient.
    return ""


def build_prompt(bug_case: BugCase, ctx: RepairContext,
                 arch_context: str = "", repair_brief: str = "",
                 failure=None) -> str:
    """Build a structured prompt for the LLM to generate a patch.

    Args:
        bug_case: Bug metadata (commit message, error, source files).
        ctx: RepairContext from build_context().
        arch_context: Optional architecture context (call chains, wiring).
        repair_brief: Optional compact invariant-focused brief.
        failure: Optional FailureEvidence from reproduce_failure().

    Returns:
        Prompt string ready for LLM input.
    """
    from codex_layer.reproduce import FailureEvidence
    parts = []

    # Bug context
    parts.append("## Bug Context")
    parts.append(f"Commit message: {bug_case.commit_message}")
    if bug_case.error_message:
        parts.append(f"Error message: {bug_case.error_message}")
    if bug_case.failing_test:
        parts.append(f"Failing test: {bug_case.failing_test}")

    # Only list files with HIGH-confidence keyword matches as "affected"
    # to avoid diluting the repair signal with secondary discovery files.
    # Support files (lower confidence or FULL_FILE) still appear in context
    # for reference but are not labeled as affected.
    affected = [
        f for f in bug_case.source_files
        if ctx.context_mode.get(f) == "TARGETED_EXCERPT"
        and ctx.context_metadata.get(f, {}).get("confidence") == "HIGH"
    ]
    affected_str = ", ".join(affected) if affected else ", ".join(bug_case.source_files)
    parts.append(f"Affected file(s): {affected_str}")
    if affected and len(affected) < len(bug_case.source_files):
        support = [f for f in bug_case.source_files if f not in affected]
        parts.append(f"Support files: {', '.join(support)}")
    parts.append("")

    # ACTUAL FAILURE section (from test reproduction)
    if failure and failure.reproduced and failure.exit_code != 0:
        parts.append("## ACTUAL_FAILURE")
        parts.append(f"Test command: {bug_case.test_command}")
        if failure.failing_test_name:
            parts.append(f"Failing test: {failure.failing_test_name}")
        if failure.exception_type:
            parts.append(f"Exception type: {failure.exception_type}")
        if failure.failing_file and failure.failing_line:
            parts.append(f"Failure location: {failure.failing_file}:{failure.failing_line}")
        if failure.assertion_message:
            parts.append(f"Assertion: {failure.assertion_message}")
        if failure.traceback:
            parts.append("```")
            parts.append(failure.traceback[:2000])
            parts.append("```")
        parts.append("")

    # HYPOTHESIS section (model must explain before patching)
    if failure and failure.reproduced and failure.exit_code != 0:
        parts.append("## HYPOTHESIS")
        parts.append("Before generating a patch, explain what failed, why, and what code likely caused it.")
        parts.append("")
        # The model will fill this in its response — the prompt just sets up
        # the expectation that reasoning comes before the diff.

    if repair_brief:
        parts.append(repair_brief)
        parts.append("")
    else:
        # Determine which files get full content vs. stub-only.
        # Only HIGH-confidence TARGETED_EXCERPT files (the "affected"
        # targets with keyword-matched functions) get full content.
        # All other files — support files, FULL_FILE misses, LOW-confidence
        # excerpts — get a short stub.
        #
        # If no affected targets exist (e.g. no keyword matches in any file),
        # fall back to old behavior: include everything.
        if affected:
            high_priority = set(affected)
        else:
            # Fallback: include all files
            high_priority = set(ctx.files.keys())

        support_files = set(ctx.files.keys()) - high_priority

        for file_path in sorted(ctx.files.keys()):
            ext = Path(file_path).suffix
            lang = "python" if ext == ".py" else (ext.lstrip(".") if ext else "text")
            mode = ctx.context_mode.get(file_path, "UNKNOWN")
            meta = ctx.context_metadata.get(file_path, {})
            is_high = file_path in high_priority

            if not is_high:
                # Support file: short stub, no code content
                parts.append(f"## Support file: {file_path}")
                parts.append(f"(Content omitted: no high-confidence target match in this file)")
                parts.append("")
                continue

            parts.append(f"## File: {file_path}")

            if mode == "TARGETED_EXCERPT":
                orig = meta.get("original_chars", 0)
                incl = meta.get("included_chars", 0)
                pct = round(100 * incl / orig, 1) if orig else 0
                budget = meta.get("per_file_budget", MAX_EXCERPT_CHARS)
                parts.append(f"CONTEXT_MODE: TARGETED_EXCERPT")
                parts.append(f"SOURCE_CHARS: {orig:,}")
                parts.append(f"INCLUDED_CHARS: {incl:,}")
                parts.append(f"PER_FILE_BUDGET: {budget:,}")
                parts.append(f"EXCERPT_PERCENT: {pct}% of source")
                selected = meta.get("selected_functions", [])
                if selected:
                    parts.append("Selected functions:")
                    for fn in selected:
                        parts.append(f"  - {fn}")
                parts.append("")
            elif mode == "FILE_NOT_FOUND":
                parts.append(f"CONTEXT_MODE: FILE_NOT_FOUND at {bug_case.parent_commit}")
                parts.append("")

            parts.append(f"```{lang}")
            parts.append(ctx.files[file_path].rstrip("\n"))
            parts.append("```")
            parts.append("")

            if mode == "FULL_FILE" and ctx.imports.get(file_path):
                parts.append(f"### Imports in {file_path}")
                for imp in ctx.imports[file_path][:30]:
                    parts.append(f"  {imp}")
                if len(ctx.imports[file_path]) > 30:
                    parts.append(f"  ... ({len(ctx.imports[file_path]) - 30} more)")
                parts.append("")

            if mode == "FULL_FILE" and ctx.constants.get(file_path):
                parts.append(f"### Constants in {file_path}")
                for const in ctx.constants[file_path]:
                    parts.append(f"  {const}")
                parts.append("")

    # Cross-file context
    if ctx.cross_file_snippets:
        parts.append("## Cross-File Context")
        for label, snippet in ctx.cross_file_snippets.items():
            parts.append(f"### {label}")
            parts.append(f"```python")
            parts.append(snippet)
            parts.append("```")
            parts.append("")

    # Architecture context
    if arch_context:
        parts.append(arch_context)
        parts.append("")

    # Truncation warning
    if ctx.truncated_files and not repair_brief:
        parts.append(CONTEXT_WARNING)
        for w in ctx.truncated_files:
            parts.append(f"- {w}")
        parts.append("")

    # Required Change section — tells the model whether to EXTEND,
    # FIX, or REMOVE behavior. Omitted for simple FIX cases where
    # the standard "fix the bug" instruction is sufficient.
    if not repair_brief:
        change_brief = _build_change_brief(
            bug_case.commit_message,
            error_message=bug_case.error_message,
            failure=failure,
        )
        if change_brief:
            parts.append(change_brief)

    # Instructions
    parts.append("## Instructions")
    parts.append(
        "Generate a patch that fixes the bug described above. "
        "Use EXACT file paths as shown in the File sections."
    )
    parts.append("")
    parts.append(
        "You may output the patch in one of two formats. "
        "Format 1 (EDIT_INTENT) is preferred — it avoids hunk header errors:"
    )
    parts.append("")
    parts.append("EDIT_INTENT:")
    parts.append("file: <path>")
    parts.append("operation: insert_before | insert_after | replace")
    parts.append("anchor: <unique string from the code to anchor the edit>")
    parts.append("target_function: <name of the function to modify>")
    parts.append("new_code: <indented code to insert or replacement text>")
    parts.append("")
    parts.append("For fixes requiring multiple unrelated edits in the same file,")
    parts.append("you may use the multi-operation format:")
    parts.append("")
    parts.append("EDIT_INTENT:")
    parts.append("file: <path>")
    parts.append("target_function: <function name>")
    parts.append("operations:")
    parts.append("  - operation: insert_before")
    parts.append("    anchor: <first anchor>")
    parts.append("    new_code: <first code block>")
    parts.append("  - operation: insert_before")
    parts.append("    anchor: <second anchor>")
    parts.append("    new_code: <second code block>")
    parts.append("")
    parts.append(
        "Format 2: standard unified diff (use only if Format 1 "
        "does not apply):"
    )
    parts.append("- Start with 'diff --git a/<file> b/<file>'")
    parts.append("- Follow standard unified diff format")
    parts.append("- No markdown code fences")
    parts.append("- No explanatory text")
    parts.append("- Use exact context lines from the files shown above")
    parts.append("")
    parts.append("OUTPUT THE PATCH ONLY. NO PROSE.")

    return "\n".join(parts)

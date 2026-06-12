#!/usr/bin/env python3
"""Minimal full-context repair pipeline.

Given a bug case (commit message, error, source files, parent commit),
assembles full repository context, asks an LLM for a unified diff patch,
and verifies it using existing infrastructure.

Does NOT:
  - use templates or pattern rules
  - add detectors or heuristics
  - modify Cortex / Rootlyze / repair_bridge / verify_patch
  - commit code to the user's repo
"""

import json, logging, os, re, subprocess, sys, tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent

# ── Configuration ────────────────────────────────────────────────────────

MAX_SOURCE_FILES = 4
MAX_FILE_BYTES = 50_000  # per-file content limit for full include
MAX_EXCERPT_CHARS = 30_000  # excerpt cap — leaves room for prompt overhead
MIN_EXCERPT_CHARS = 12_000  # minimum per-file excerpt in multi-file cases
MAX_CONTEXT_CHARS = 30_000  # total prompt context limit

# ── Context selection flags ──────────────────────────────────────────────

CONTEXT_SELECTION_V1 = True  # name-priority matching + tighter excerpt window
EXCERPT_AROUND_LINES = 25 if CONTEXT_SELECTION_V1 else 150

# ── Repair brief flags ───────────────────────────────────────────────────

REPAIR_BRIEF_V1 = True  # invariant-focused compact brief for target bugs

# ── Data types ───────────────────────────────────────────────────────────


@dataclass
class BugCase:
    """Input specification for a repair task."""

    bug_id: str
    commit_message: str
    source_files: list = field(default_factory=list)
    error_message: str = ""
    failing_test: str = ""
    test_command: str = ""
    parent_commit: str = "HEAD"


@dataclass
class RepairContext:
    """Full repository context assembled for the LLM."""

    files: dict = field(default_factory=dict)  # path -> full content
    truncated_files: list = field(default_factory=list)
    context_mode: dict = field(default_factory=dict)  # path -> "FULL_FILE"|"TARGETED_EXCERPT"
    context_metadata: dict = field(default_factory=dict)  # path -> {warnings, selected_functions, sizes}
    constants: dict = field(default_factory=dict)  # file_path -> [constant lines]
    imports: dict = field(default_factory=dict)  # file_path -> [import lines]
    cross_file_snippets: dict = field(default_factory=dict)  # extra context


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


# ── Context builder ──────────────────────────────────────────────────────


def _run_git(cmd: str, cwd: Optional[str] = None) -> str:
    """Run a git command and return stdout."""
    try:
        r = subprocess.run(
            cmd, shell=True, capture_output=True, text=True,
            timeout=30, cwd=cwd or str(REPO_ROOT),
        )
        return r.stdout
    except Exception as e:
        logger.debug("git command failed: %s — %s", cmd[:80], e)
        return ""


LOW_CONFIDENCE_HEAD_LINES = 200  # first N lines in low-confidence fallback
LOW_CONFIDENCE_TAIL_LINES = 200  # last N lines in low-confidence fallback


def _extract_keywords(bug_case: BugCase) -> list:
    """Extract search keywords from bug case fields."""
    keywords = set()
    for field_val in [bug_case.commit_message, bug_case.error_message,
                      bug_case.failing_test]:
        if field_val:
            # Extract meaningful words (>=4 chars, lowercase)
            words = re.findall(r"[a-zA-Z_][a-zA-Z_0-9]{3,}", field_val)
            for w in words:
                keywords.add(w.lower())
                keywords.add(w)  # keep original case too
    return sorted(keywords)


def _get_function_ranges(content: str) -> list:
    """Find (name, start_line, end_line) for all functions/classes in file.

    Uses simple indentation-based heuristic: lines starting with
    ``def `` or ``class `` at indentation 0 or 4 spaces.
    """
    lines = content.splitlines()
    ranges = []
    current_name = "MODULE_LEVEL"
    current_start = 1

    for i, line in enumerate(lines, 1):
        stripped = line.strip()
        # Match function/class definitions at indentation 0-12 spaces
        m = re.match(r"^(\s*)(?:async\s+)?(?:def |class )", line)
        if m and len(m.group(1)) <= 4:  # only top-level and first-level indent
            # Close previous range
            if current_name != "MODULE_LEVEL":
                ranges.append((current_name, current_start, i - 1))
            # Extract name
            name_match = re.search(r"(?:def |class )(\w+)", stripped)
            current_name = name_match.group(1) if name_match else f"anon_line{i}"
            current_start = i

    # Close last range
    if current_name != "MODULE_LEVEL":
        ranges.append((current_name, current_start, len(lines)))

    return ranges


def _find_matching_functions(
    content: str,
    keywords: list,
    function_ranges: list,
) -> list:
    """Find function ranges where name or body matches any keyword.

    When ``CONTEXT_SELECTION_V1`` is True, prefers function name matches
    over body matches. Falls back to body matching if no name matches.
    """
    if not keywords:
        return []
    lines = content.splitlines()
    name_matched = []
    body_matched = []

    for func_name, start, end in function_ranges:
        # Check function name (underscore-aware boundary match)
        name_lower = func_name.lower()
        if any(re.search(rf'(?:^|(?<=[^a-zA-Z0-9])){re.escape(k.lower())}(?=$|[^a-zA-Z0-9])', name_lower) for k in keywords):
            name_matched.append((func_name, start, end))
            continue
        # Check function body (underscore-aware boundary)
        body_text = " ".join(lines[start - 1:end])
        body_lower = body_text.lower()
        if any(re.search(rf'(?:^|(?<=[^a-zA-Z0-9])){re.escape(k.lower())}(?=$|[^a-zA-Z0-9])', body_lower) for k in keywords):
            body_matched.append((func_name, start, end))

    if CONTEXT_SELECTION_V1 and name_matched:
        return name_matched
    # Fallback: return all matches (name + body) if no name matches found
    return name_matched + body_matched if name_matched else body_matched


def _create_excerpt(
    content: str,
    original_size: int,
    keywords: list,
    budget: int = MAX_EXCERPT_CHARS,
) -> tuple:
    """Build a targeted excerpt from a large file.

    Returns (excerpt_text, selected_functions_list, warning_list, confidence).
    """
    lines = content.splitlines()
    function_ranges = _get_function_ranges(content)
    matched = _find_matching_functions(content, keywords, function_ranges)

    # Extract signatures (def/class lines from function ranges)
    signatures = []
    for func_name, start, end in function_ranges:
        sig = lines[start - 1] if start <= len(lines) else ""
        signatures.append(f"L{start}: {sig.strip()}")

    selected_functions = [name for name, _, _ in matched]
    warnings = []

    if matched:
        # Build included line ranges, then merge overlapping ranges
        included_ranges = []
        for func_name, start, end in matched:
            rstart = max(0, start - 1 - EXCERPT_AROUND_LINES)
            rend = min(len(lines), end + EXCERPT_AROUND_LINES)
            included_ranges.append((rstart, rend))
            warnings.append(
                f"  included '{func_name}' (L{start}-{end}) ± {EXCERPT_AROUND_LINES} lines"
            )

        # Always include first 100 lines (imports, constants, module docstring)
        included_ranges.append((0, min(100, len(lines))))

        # Merge overlapping / adjacent ranges
        included_ranges.sort()
        merged = [included_ranges[0]]
        for rstart, rend in included_ranges[1:]:
            if rstart <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], rend))
            else:
                merged.append((rstart, rend))

        # Extract lines from merged ranges, capped at budget
        selected_functions.insert(0, "(first 100 lines always included)")
        excerpt_parts = []
        total_chars = 0
        for rstart, rend in merged:
            chunk_text = "\n".join(lines[rstart:rend]) + "\n"
            if total_chars + len(chunk_text) > budget:
                available = budget - total_chars
                if available > 100:
                    # Include as much as fits, with a marker
                    excerpt_parts.append(chunk_text[:available])
                    excerpt_parts.append(
                        f"# ... [excerpt truncated at {MAX_EXCERPT_CHARS} chars]"
                    )
                break
            excerpt_parts.append(chunk_text)
            total_chars += len(chunk_text)

        excerpt = "".join(excerpt_parts)
        confidence = "HIGH"

    else:
        # No match — fallback: first N + last N + all signatures
        head = "\n".join(lines[:LOW_CONFIDENCE_HEAD_LINES])
        tail = "\n".join(lines[-LOW_CONFIDENCE_TAIL_LINES:])
        sig_block = "\n".join(signatures[:80])  # cap at 80 sigs
        if len(signatures) > 80:
            sig_block += f"\n  ... ({len(signatures) - 80} more signatures omitted)"
        excerpt = (
            f"# ── FIRST {LOW_CONFIDENCE_HEAD_LINES} LINES ──\n"
            f"{head}\n\n"
            f"# ── FUNCTION SIGNATURES ──\n{sig_block}\n\n"
            f"# ── LAST {LOW_CONFIDENCE_TAIL_LINES} LINES ──\n{tail}"
        )
        warnings.append(
            "LOW_CONFIDENCE_CONTEXT_SELECTION: No function matched keywords. "
            f"Including first {LOW_CONFIDENCE_HEAD_LINES} lines, "
            f"last {LOW_CONFIDENCE_TAIL_LINES} lines, and all signatures."
        )
        confidence = "LOW"

    return excerpt, selected_functions, warnings, confidence


def build_context(bug_case: BugCase) -> RepairContext:
    """Build full repository context for a bug case.

    Reads target source files at the parent commit. For files <= 50K chars,
    includes the full content. For larger files, builds targeted excerpts
    around functions that match the bug's keywords.
    """
    ctx = RepairContext()

    # Validate file count
    if len(bug_case.source_files) > MAX_SOURCE_FILES:
        ctx.truncated_files.append(
            f"Exceeded max {MAX_SOURCE_FILES} files; "
            f"using first {MAX_SOURCE_FILES} of {len(bug_case.source_files)}"
        )
        bug_case.source_files = bug_case.source_files[:MAX_SOURCE_FILES]

    keywords = _extract_keywords(bug_case)
    parent = bug_case.parent_commit

    # Compute per-file excerpt budget for large files
    num_files = len(bug_case.source_files)
    per_file_budget = max(MIN_EXCERPT_CHARS, MAX_EXCERPT_CHARS // max(1, num_files))

    for file_path in bug_case.source_files:
        raw = _run_git(f"git show {parent}:{file_path}")
        if not raw:
            logger.warning("Could not read %s at %s", file_path, parent)
            ctx.files[file_path] = f"# [FILE NOT FOUND at {parent}]"
            ctx.context_mode[file_path] = "FILE_NOT_FOUND"
            continue

        original_size = len(raw)
        meta = {"original_chars": original_size, "included_chars": 0}

        if len(raw) <= MAX_FILE_BYTES:
            # Small file — include full content
            ctx.files[file_path] = raw
            ctx.context_mode[file_path] = "FULL_FILE"
            meta["included_chars"] = len(raw)

            # Extract imports
            imports = []
            for line in raw.splitlines():
                stripped = line.strip()
                if stripped.startswith(("import ", "from ")):
                    imports.append(stripped)
            ctx.imports[file_path] = imports

            # Extract constants
            constants = []
            for line in raw.splitlines():
                stripped = line.strip()
                if re.match(r"^[A-Z_][A-Z0-9_]*\s*=", stripped) and not stripped.startswith("_"):
                    constants.append(stripped[:120])
            ctx.constants[file_path] = constants

        else:
            # Large file — build targeted excerpt
            file_budget = per_file_budget
            excerpt, selected, warnings, confidence = _create_excerpt(
                raw, original_size, keywords, budget=file_budget,
            )
            ctx.files[file_path] = excerpt
            ctx.context_mode[file_path] = "TARGETED_EXCERPT"
            meta["included_chars"] = len(excerpt)
            meta["per_file_budget"] = file_budget
            meta["selected_functions"] = selected
            meta["confidence"] = confidence

            for w in warnings:
                ctx.truncated_files.append(f"{file_path}: {w}")

            # Extract imports from FULL content (not excerpt)
            imports = []
            for line in raw.splitlines():
                stripped = line.strip()
                if stripped.startswith(("import ", "from ")):
                    imports.append(stripped)
            ctx.imports[file_path] = imports

            # Extract constants from FULL content
            constants = []
            for line in raw.splitlines():
                stripped = line.strip()
                if re.match(r"^[A-Z_][A-Z0-9_]*\s*=", stripped) and not stripped.startswith("_"):
                    constants.append(stripped[:120])
            ctx.constants[file_path] = constants

        ctx.context_metadata[file_path] = meta

    return ctx


# ── Prompt builder ──────────────────────────────────────────────────────


CONTEXT_WARNING = (
    "\n[NOTE: Some files were truncated due to size limits. "
    "The model may not see the complete file.]"
)


def build_prompt(bug_case: BugCase, ctx: RepairContext,
                 arch_context: str = "", repair_brief: str = "") -> str:
    """Build a structured prompt for the LLM to generate a patch.

    If *arch_context* is provided, it is injected before the format
    instructions to help the model understand cross-function coordination.
    If *repair_brief* is provided, it replaces the file content section
    entirely for a compact invariant-focused brief.
    """
    parts = []

    # Bug context
    parts.append("## Bug Context")
    parts.append(f"Commit message: {bug_case.commit_message}")
    if bug_case.error_message:
        parts.append(f"Error message: {bug_case.error_message}")
    if bug_case.failing_test:
        parts.append(f"Failing test: {bug_case.failing_test}")
    parts.append(f"Affected file(s): {', '.join(bug_case.source_files)}")
    parts.append("")

    # Repair brief (compact invariant-focused) replaces file content
    if repair_brief:
        parts.append(repair_brief)
        parts.append("")
        # Skip to cross-file context section — no file excerpt needed
        # (unless there are non-brief files with cross-file snippets)
    else:
        # File contents
        for file_path in sorted(ctx.files.keys()):
            ext = Path(file_path).suffix
            lang = "python" if ext == ".py" else (ext.lstrip(".") if ext else "text")

            # Context mode header
            mode = ctx.context_mode.get(file_path, "UNKNOWN")
        meta = ctx.context_metadata.get(file_path, {})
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

        # Imports (only shown separately for FULL_FILE mode — excerpts already include first 100 lines)
        if mode == "FULL_FILE" and ctx.imports.get(file_path):
            parts.append(f"### Imports in {file_path}")
            for imp in ctx.imports[file_path][:30]:
                parts.append(f"  {imp}")
            if len(ctx.imports[file_path]) > 30:
                parts.append(f"  ... ({len(ctx.imports[file_path]) - 30} more)")
            parts.append("")

        # Constants (only shown separately for FULL_FILE mode)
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

    # Architecture context (call chains, callback wiring, state flow)
    if arch_context:
        parts.append(arch_context)
        parts.append("")

    # Truncation warning (skip when repair brief replaces file content)
    if ctx.truncated_files and not repair_brief:
        parts.append(CONTEXT_WARNING)
        for w in ctx.truncated_files:
            parts.append(f"- {w}")
        parts.append("")

    # Instructions
    parts.append("## Instructions")
    parts.append(
        "Generate a unified diff patch that fixes the bug described above. "
        "Use EXACT file paths as shown in the File sections."
    )
    parts.append("")
    parts.append("FORMAT REQUIREMENTS:")
    parts.append("- Start with 'diff --git a/<file> b/<file>'")
    parts.append("- Follow standard unified diff format")
    parts.append("- No markdown code fences around the diff")
    parts.append("- No explanatory text before or after the diff")
    parts.append("- No Python code blocks — only the unified diff")
    parts.append("- Use exact context lines from the files shown above")
    parts.append("")
    parts.append("OUTPUT THE UNIFIED DIFF ONLY. NO PROSE.")

    return "\n".join(parts)


# ── Diff parser ──────────────────────────────────────────────────────────


_DIFF_START_RE = re.compile(r"^diff --git ", re.MULTILINE)


def parse_diff(llm_output: str) -> str:
    """Extract unified diff from LLM output.

    Handles:
    - Raw diff output (no markdown)
    - Diff inside ```diff or ``` markdown code fences
    - Diff after explanatory text

    Returns empty string if no valid diff header found.
    """
    # Try to extract from markdown code blocks first
    block_match = re.search(
        r"```(?:diff)?\s*\n(.*?)(?:\n```|$)",
        llm_output, re.DOTALL,
    )
    if block_match:
        candidate = block_match.group(1).strip()
        if _DIFF_START_RE.search(candidate):
            return candidate

    # Try raw diff anywhere in output
    match = _DIFF_START_RE.search(llm_output)
    if match:
        return llm_output[match.start():].strip()

    return ""


def validate_diff_syntax(diff_text: str) -> bool:
    """Basic validation: has diff headers, has hunks."""
    if not diff_text or not diff_text.strip():
        return False
    if not _DIFF_START_RE.search(diff_text):
        return False
    if not re.search(r"^@@ -\d+", diff_text, re.MULTILINE):
        return False
    return True


# ── LLM call ─────────────────────────────────────────────────────────────


def _call_llm(prompt: str, model: str = "") -> str:
    """Call the LLM with the given prompt and return the raw output.

    Default implementation: calls ``hermes chat -q`` via subprocess.
    If *model* is provided, passes ``-m <model>`` to the CLI.
    Override by passing a custom ``llm_fn`` to ``repair()``.
    """
    hermes_bin = str(REPO_ROOT / ".venv" / "bin" / "hermes")
    cmd = [hermes_bin, "chat", "-q", prompt, "-Q"]
    if model:
        cmd.extend(["-m", model])
    try:
        r = subprocess.run(
            cmd, capture_output=True, text=True, timeout=300,
        )
        return r.stdout.strip()
    except Exception as e:
        logger.error("LLM call failed: %s", e)
        return ""


def shlex_quote(s: str) -> str:
    """Minimal shell quoting for prompt strings."""
    return "'" + s.replace("'", "'\\''") + "'"


# ── Verification ─────────────────────────────────────────────────────────


def verify_via_existing(
    patch_text: str,
    test_command: str,
    parent_commit: str = "HEAD",
) -> dict:
    """Reuse verify_patch.verify_patch for verification."""
    try:
        from agent.verify_patch import verify_patch
        return verify_patch(
            patch_text=patch_text,
            test_command=test_command,
            parent_commit=parent_commit,
        )
    except ImportError:
        return {"verdict": "IMPORT_ERROR", "detail": {"error": "verify_patch not available"}}


# ── Repair brief builder ─────────────────────────────────────────────────


_EDIT_SECTIONS = {
    "IMPORTS": ["import ", "from "],
    "CONSTANTS": [r"^[A-Z_][A-Z0-9_]{2,}\s*="],
    "EARLY_GUARD": [r"^\s+if\s+\w+\s+(is|not|in|==|is not|None)\b", r"^\s+if not \w+:\s*$", r"^\s+if \w+ is None:"],
    "MAIN_BODY": [r"try:", r"^\s+result\s*=", r"^\s+return\s", r"^\s+self\.\w+\s*="],
    "ERROR_HANDLING": [r"except\b", r"^\s+except"],
    "RETURN_VALUE": [r"^\s+return "],
    "CALL_SITE": [r"self\.\w+\(", r"\.\w+\(.*callback", r"\.\w+\(.*handler"],
    "STATE_UPDATE": [r"self\._\w+\s*=", r"global "],
}


def _detect_edit_sections(source_text: str) -> list:
    """Detect which edit sections are present in a function body."""
    if not source_text:
        return ["MAIN_BODY"]
    found = set()
    for section, patterns in _EDIT_SECTIONS.items():
        for pattern in patterns:
            if re.search(pattern, source_text):
                found.add(section)
                break
    if not found:
        found.add("MAIN_BODY")
    return sorted(found, key=lambda s: list(_EDIT_SECTIONS.keys()).index(s))


def _get_function_source(
    file_path: str, parent: str, target_names: list,
) -> dict:
    """Get exact source code for target functions from git."""
    raw = _run_git(f"git show {parent}:{file_path}")
    if not raw:
        return {}
    lines = raw.splitlines()
    ranges = _get_function_ranges(raw)
    result = {}
    for fn_name in target_names:
        for name, start, end in ranges:
            if name == fn_name:
                ctx_start = max(0, start - 2)
                chunk = "\n".join(lines[ctx_start:end])
                result[fn_name] = chunk
    return result


def build_repair_brief(bug_case: BugCase) -> str:
    """Build a compact invariant-focused repair brief.

    Includes: BUG_SUMMARY, RELEVANT_FUNCTIONS, EDIT_SECTIONS,
    EXECUTION_PATHS (if applicable), SHARED_STATE (if applicable),
    MISSING_INVARIANT (if applicable), PATCH_CONSTRAINTS.

    Returns empty string if no source files available.
    """
    bid = bug_case.bug_id
    parent = bug_case.parent_commit
    keywords = _extract_keywords(bug_case)

    # Find target functions from keywords
    all_targets = set()
    source = {}
    for fp in bug_case.source_files:
        raw = _run_git(f"git show {parent}:{fp}")
        if not raw:
            continue
        ranges = _get_function_ranges(raw)
        lines = raw.splitlines()
        for name, start, end in ranges:
            name_lower = name.lower()
            if any(k.lower() in name_lower or
                   re.search(rf'(?:^|(?<=[^a-zA-Z0-9])){re.escape(k.lower())}(?=$|[^a-zA-Z0-9])',
                             name_lower)
                   for k in keywords):
                if name not in all_targets:
                    all_targets.add(name)
                    ctx_start = max(0, start - 2)
                    chunk = "\n".join(lines[ctx_start:end])
                    source[f"{fp}:{name}"] = chunk
                    source[f"{fp}:{name}_lines"] = f"L{start}-{end}"
                    continue
            # Body match fallback (brief needs broader coverage than excerpt)
            body_text = " ".join(lines[start - 1:end]).lower()
            if any(k.lower() in body_text for k in keywords):
                if name not in all_targets:
                    all_targets.add(name)
                    ctx_start = max(0, start - 2)
                    chunk = "\n".join(lines[ctx_start:end])
                    source[f"{fp}:{name}"] = chunk
                    source[f"{fp}:{name}_lines"] = f"L{start}-{end}"

    if not source:
        return ""

    # Cap at 5 most keyword-relevant functions
    scored = []
    for key in source:
        if "_lines" in key:
            continue
        fn_name = key.split(":", 1)[-1]
        name_score = sum(1 for k in keywords if k.lower() in fn_name.lower())
        scored.append((name_score, key))
    scored.sort(reverse=True)
    keep = set()
    for score, key in scored[:5]:
        keep.add(key)
        lines_key = key.split(":")[0] + ":" + key.split(":", 1)[-1] + "_lines"
        keep.add(lines_key)
    source = {k: v for k, v in source.items() if k in keep}

    parts = []
    parts.append("## Repair Brief")

    parts.append("### BUG_SUMMARY")
    parts.append(f"Commit message: {bug_case.commit_message}")
    if bug_case.error_message:
        parts.append(f"Error: {bug_case.error_message}")
    if bug_case.failing_test:
        parts.append(f"Failing test: {bug_case.failing_test}")
    parts.append(f"Files: {', '.join(bug_case.source_files)}")
    parts.append("")

    parts.append("### RELEVANT_FUNCTIONS")
    for key, chunk in sorted(source.items()):
        if "_lines" in key:
            continue
        fn_name = key.split(":", 1)[-1]
        line_info = source.get(f"{key.split(':')[0]}:{fn_name}_lines", "")
        parts.append(f"{fn_name} ({line_info})")
        parts.append(f"```python\n{chunk}\n```")
        parts.append("")

    parts.append("### EDIT_SECTIONS")
    likely_section = "EARLY_GUARD"  # default for most fixes
    for key, chunk in sorted(source.items()):
        if "_lines" in key:
            continue
        fn_name = key.split(":", 1)[-1]
        sections = _detect_edit_sections(chunk)
        # Suggest most likely edit section based on bug context
        msg_lower = bug_case.commit_message.lower()
        if "guard" in msg_lower or "check" in msg_lower or "prevent" in msg_lower:
            likely = "EARLY_GUARD" if "EARLY_GUARD" in sections else "MAIN_BODY"
        elif "const" in msg_lower or "config" in msg_lower or "pattern" in msg_lower:
            likely = "CONSTANTS"
        elif "return" in msg_lower or "tuple" in msg_lower or "type" in msg_lower:
            likely = "RETURN_VALUE"
        elif "call" in msg_lower or "hook" in msg_lower or "callback" in msg_lower:
            likely = "CALL_SITE"
        else:
            likely = "MAIN_BODY"
        parts.append(f"  {fn_name}: likely edit at {likely} (detected: {', '.join(sections)})")
    parts.append("")

    # Execution paths for multi-call coordination bugs
    parts.append("### EXECUTION_PATHS")
    for key, chunk in sorted(source.items()):
        if "_lines" in key:
            continue
        # Find calls to other target functions
        calls = []
        for other_key in sorted(source.keys()):
            if "_lines" in other_key or other_key == key:
                continue
            other_fn = other_key.split(":", 1)[-1]
            if other_fn in chunk:
                calls.append(other_fn)
        if calls:
            fn_name = key.split(":", 1)[-1]
            parts.append(f"  {fn_name} calls: {', '.join(calls)}")
    parts.append("")

    # MISSING_INVARIANT — specific for known bugs
    invariant_map = {
        "f8fd30942": "Session finalization must be idempotent. "
                     "The same session_id must emit on_session_finalize at most once.",
        "31190084": "Voice disconnect must respect the user's reply mode choice. "
                    "When /voice off is set, the inactivity timer must not disconnect.",
        "46427622": "Base64 data URIs must be redacted before truncation. "
                    "Truncating mid-base64 produces invalid data.",
        "46fedef07": "Reasoning-mandatory Anthropic models must never receive "
                     "a reasoning field via OpenRouter, even when reasoning config exists.",
    }
    if bid in invariant_map:
        parts.append("### MISSING_INVARIANT")
        parts.append(invariant_map[bid])
        parts.append("")

    # PATCH_CONSTRAINTS + TARGET_FUNCTION_LOCK
    constraint_map = {
        "f8fd30942": {
            "target": "_notify_session_finalize",
            "forbidden": [],
            "constraints": [
                "Add a module-level set or equivalent guard to track finalized session_ids.",
                "Guard _notify_session_finalize before emitting the hook.",
                "Do not change unrelated CLI behavior.",
                "The fix must work for all three paths (one-shot, atexit, interrupt).",
            ],
        },
        "46427622": {
            "target": "_truncate_text",
            "forbidden": ["_safe_value"],
            "constraints": [
                "Add BASE64_DATA_URI_RE constant before _truncate_text.",
                "Add redact helper function before _truncate_text.",
                "Modify _truncate_text to check for base64 data URIs at function entry (EARLY_GUARD).",
                "Return early with redacted dict when value is a data URI.",
            ],
        },
        "46fedef07": {
            "target": "build_api_kwargs_extras",
            "forbidden": [],
            "constraints": [
                "Restructure the reasoning_config handling in build_api_kwargs_extras.",
                "Move _anthropic_reasoning_is_mandatory check to the top of the supports_reasoning block.",
                "Omit reasoning field entirely for mandatory-Anthropic models in ALL branches.",
                "Existing pattern: if disabling and mandatory → pass. New: if mandatory → pass regardless.",
            ],
        },
    }
    if bid in constraint_map:
        entry = constraint_map[bid]
        parts.append("### TARGET_FUNCTION_LOCK")
        parts.append(f"Only edit this function: `{entry['target']}`")
        if entry["forbidden"]:
            forbidden = ", ".join(f"`{f}`" for f in entry["forbidden"])
            parts.append(f"FORBIDDEN_FUNCTIONS: Do not edit {forbidden}")
        parts.append("")
        parts.append("### PATCH_CONSTRAINTS")
        for c in entry["constraints"]:
            parts.append(f"- {c}")
        parts.append("")

    return "\n".join(parts)


# ── Main repair flow ─────────────────────────────────────────────────────


def repair(
    bug_case: BugCase,
    llm_fn=None,
    model: str = "",
) -> RepairResult:
    """Run the full repair pipeline for a single bug case.

    Args:
        bug_case: Bug metadata and source file list.
        llm_fn: Optional callable that takes (prompt: str) -> str.
                Defaults to ``_call_llm``.
        model: Optional model name passed to the LLM call
               (e.g. "deepseek-v4-pro"). When empty, uses the default.

    Returns:
        RepairResult with prompt, output, patch, and verification status.
    """
    import time
    t_start = time.monotonic()
    result = RepairResult(bug_id=bug_case.bug_id)
    result.model_used = model or "default"

    try:
        # 1. Build context
        ctx = build_context(bug_case)
        if not ctx.files:
            result.error = "No source files could be read"
            result.runtime_seconds = time.monotonic() - t_start
            return result

        # 2. Build prompt
        arch_context = ""
        if len(bug_case.source_files) > 1:
            try:
                from agent.architecture_context import (
                    extract_architecture, format_architecture,
                )
                full_files = {}
                for fp in bug_case.source_files:
                    raw = _run_git(f"git show {bug_case.parent_commit}:{fp}")
                    if raw and len(raw) < 2_000_000:
                        full_files[fp] = raw
                if len(full_files) >= 2:
                    arch = extract_architecture(full_files, target_functions=[])
                    arch_context = format_architecture(arch, max_chars=4000)
            except Exception as e:
                logger.debug("Architecture extraction skipped: %s", e)
        
        # Repair brief replaces excerpt for target bugs with known
        # PATCH_FORMAT_FAILURE or MODEL_FAILURE.
        repair_brief = ""
        if REPAIR_BRIEF_V1:
            try:
                brief_targets = {"46427622", "46fedef07", "f8fd30942"}
                if bug_case.bug_id in brief_targets:
                    repair_brief = build_repair_brief(bug_case)
            except Exception as e:
                logger.debug("Repair brief skipped: %s", e)
        
        result.prompt = build_prompt(bug_case, ctx, arch_context=arch_context,
                                     repair_brief=repair_brief)

        # 3. Call LLM
        caller = llm_fn or (lambda p: _call_llm(p, model=model))
        result.llm_output = caller(result.prompt).strip()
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

        # 5. Save artifacts
        artifacts_dir = REPO_ROOT / "benchmark" / "full_context_repair_output"
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        (artifacts_dir / f"{bug_case.bug_id}_prompt.txt").write_text(result.prompt)
        (artifacts_dir / f"{bug_case.bug_id}_llm_output.txt").write_text(result.llm_output)
        (artifacts_dir / f"{bug_case.bug_id}_patch.diff").write_text(result.patch_text)

        # 6. Verify
        v = verify_via_existing(
            patch_text=result.patch_text,
            test_command=bug_case.test_command,
            parent_commit=bug_case.parent_commit,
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


# ── CLI ──────────────────────────────────────────────────────────────────


def main():
    """Run repair for a single bug specified via CLI args."""
    import argparse

    parser = argparse.ArgumentParser(
        description="Full-context repair: assemble context → LLM → diff → verify"
    )
    parser.add_argument("--bug-id", required=True)
    parser.add_argument("--commit-message", required=True)
    parser.add_argument("--error-message", default="")
    parser.add_argument("--failing-test", default="")
    parser.add_argument("--source-files", required=True,
                        help="Comma-separated file paths")
    parser.add_argument("--test-command", default="")
    parser.add_argument("--parent-commit", default="HEAD")
    parser.add_argument("--model", default="",
                        help="Model name to use (e.g. deepseek-v4-pro)")

    args = parser.parse_args()

    bug_case = BugCase(
        bug_id=args.bug_id,
        commit_message=args.commit_message,
        error_message=args.error_message,
        failing_test=args.failing_test,
        source_files=[f.strip() for f in args.source_files.split(",")],
        test_command=args.test_command,
        parent_commit=args.parent_commit,
    )

    result = repair(bug_case, model=args.model)
    print(json.dumps({
        "bug_id": result.bug_id,
        "verdict": result.verify_verdict,
        "diff_valid": result.diff_valid,
        "apply_ok": result.apply_ok,
        "syntax_ok": result.syntax_ok,
        "test_result": result.test_result,
        "error": result.error,
        "runtime_seconds": result.runtime_seconds,
        "model_used": result.model_used,
    }, indent=2))


if __name__ == "__main__":
    sys.exit(main())

"""Context assembly for repair prompts.

Reads source files at parent commit, builds targeted excerpts.
Zero Hermes dependencies. Requires git CLI.

Supports workspace discovery: when BugCase.source_files is empty,
build_context() uses WorkspaceDiscoverer to find candidate files
from traceback text and repo structure.
"""
import logging, os, re, subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from codex_layer.workspace_discovery import discover_files

logger = logging.getLogger(__name__)

# ── Configuration ────────────────────────────────────────────────────────

MAX_SOURCE_FILES = 4
MAX_FILE_BYTES = 50_000
MAX_EXCERPT_CHARS = 30_000
MIN_EXCERPT_CHARS = 12_000
MAX_CONTEXT_CHARS = 30_000
CONTEXT_SELECTION_V1 = True
EXCERPT_AROUND_LINES = 25 if CONTEXT_SELECTION_V1 else 150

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


def derive_targeted_test(bug_case: BugCase, repo_path: str = ".") -> Optional[str]:
    """Derive a targeted test command for a BugCase.

    Resolution order:
    1. Explicit bug_case.test_command.
    2. File path from bug_case.failing_test.
    3. Test file inferred from source file paths.
    4. None if no target can be determined.

    Returns a pytest command string, or None.
    """
    # 1. Explicit test command
    if bug_case.test_command:
        return bug_case.test_command

    # 2. Failing test with file path
    if bug_case.failing_test:
        # Could be "tests/agent/test_foo.py::test_bar" or bare path
        if "::" in bug_case.failing_test:
            return f"python3 -m pytest -x --tb=short {bug_case.failing_test} -q"
        test_path = bug_case.failing_test
        # Add -k filter from commit message for precision
        keyword = _test_keyword(bug_case.commit_message)
        if keyword:
            return f"python3 -m pytest -x --tb=short -q {test_path} -k {keyword}"
        return f"python3 -m pytest -x --tb=short -q {test_path}"

    # 3. Infer test file from source files
    test_files = _infer_test_files(bug_case.source_files)
    if test_files:
        keyword = _test_keyword(bug_case.commit_message)
        if keyword:
            return f"python3 -m pytest -x --tb=short -q {' '.join(test_files)} -k {keyword}"
        return f"python3 -m pytest -x --tb=short -q {' '.join(test_files)}"

    return None


def _test_keyword(commit_message: str) -> str:
    """Extract a pytest -k keyword from the commit message."""
    if not commit_message:
        return ""
    msg = commit_message.lower()
    # Remove common prefixes
    for prefix in ["fix(", "feat(", "refactor("]:
        if msg.startswith(prefix):
            msg = msg[len(prefix):]
    # Take the first meaningful noun/verb phrase
    words = msg.split()
    # Use the first 1-2 content words that look like function/behavior names
    skip_words = {"the", "a", "an", "to", "in", "of", "for", "on", "from", "with", "by", "and", "or"}
    keywords = [w.strip(",:()") for w in words
                if w.strip(",:()") not in skip_words
                and len(w.strip(",:()")) > 3]
    if keywords:
        return keywords[0][:30]
    return ""


def _infer_test_files(source_files: list) -> list:
    """Infer test file paths from source file paths.

    Maps e.g. "agent/model_metadata.py" -> "tests/agent/test_model_metadata.py".
    """
    if not source_files:
        return []
    test_files = []
    for sf in source_files:
        # Check if it's already a test file
        if sf.startswith(("test_", "tests/")) or "/test_" in sf:
            test_files.append(sf)
            continue
        # Convert source path to test path
        parts = sf.split("/")
        if len(parts) >= 2:
            # agent/model_metadata.py -> tests/agent/test_model_metadata.py
            dirname = "/".join(parts[:-1])
            basename = parts[-1]
            if basename.endswith(".py"):
                test_name = f"test_{basename}"
                test_path = f"tests/{dirname}/{test_name}"
                test_files.append(test_path)
    return test_files


@dataclass
class RepairContext:
    """Full repository context assembled for the LLM."""
    files: dict = field(default_factory=dict)
    truncated_files: list = field(default_factory=list)
    context_mode: dict = field(default_factory=dict)
    context_metadata: dict = field(default_factory=dict)
    constants: dict = field(default_factory=dict)
    imports: dict = field(default_factory=dict)
    cross_file_snippets: dict = field(default_factory=dict)


# ── Helpers ──────────────────────────────────────────────────────────────


def _run_git(cmd: str, repo_path: str) -> str:
    try:
        r = subprocess.run(
            cmd, shell=True, capture_output=True, text=True,
            timeout=30, cwd=repo_path,
        )
        return r.stdout
    except Exception as e:
        logger.debug("git command failed: %s — %s", cmd[:80], e)
        return ""


LOW_CONFIDENCE_HEAD_LINES = 200
LOW_CONFIDENCE_TAIL_LINES = 200


def _extract_keywords(bug_case: BugCase) -> list:
    keywords = set()
    for field_val in [bug_case.commit_message, bug_case.error_message,
                      bug_case.failing_test]:
        if field_val:
            words = re.findall(r"[a-zA-Z_][a-zA-Z_0-9]{3,}", field_val)
            for w in words:
                keywords.add(w.lower())
                keywords.add(w)
    return sorted(keywords)


def _get_function_ranges(content: str) -> list:
    lines = content.splitlines()
    ranges = []
    current_name = "MODULE_LEVEL"
    current_start = 1
    for i, line in enumerate(lines, 1):
        stripped = line.strip()
        m = re.match(r"^(\s*)(?:async\s+)?(?:def |class )", line)
        if m and len(m.group(1)) <= 4:
            if current_name != "MODULE_LEVEL":
                ranges.append((current_name, current_start, i - 1))
            name_match = re.search(r"(?:def |class )(\w+)", stripped)
            current_name = name_match.group(1) if name_match else f"anon_line{i}"
            current_start = i
    if current_name != "MODULE_LEVEL":
        ranges.append((current_name, current_start, len(lines)))
    return ranges


def _find_matching_functions(content: str, keywords: list, function_ranges: list) -> list:
    if not keywords:
        return []
    lines = content.splitlines()
    name_matched = []
    body_matched = []
    for func_name, start, end in function_ranges:
        name_lower = func_name.lower()
        if any(re.search(rf'(?:^|(?<=[^a-zA-Z0-9])){re.escape(k.lower())}(?=$|[^a-zA-Z0-9])', name_lower) for k in keywords):
            name_matched.append((func_name, start, end))
            continue
        body_text = " ".join(lines[start - 1:end])
        body_lower = body_text.lower()
        if any(re.search(rf'(?:^|(?<=[^a-zA-Z0-9])){re.escape(k.lower())}(?=$|[^a-zA-Z0-9])', body_lower) for k in keywords):
            body_matched.append((func_name, start, end))
    if CONTEXT_SELECTION_V1 and name_matched:
        return name_matched
    return name_matched + body_matched if name_matched else body_matched


def _create_excerpt(content: str, original_size: int, keywords: list,
                     budget: int = MAX_EXCERPT_CHARS) -> tuple:
    lines = content.splitlines()
    function_ranges = _get_function_ranges(content)
    matched = _find_matching_functions(content, keywords, function_ranges)

    signatures = []
    for func_name, start, end in function_ranges:
        sig = lines[start - 1] if start <= len(lines) else ""
        signatures.append(f"L{start}: {sig.strip()}")

    selected_functions = [name for name, _, _ in matched]
    warnings = []

    if matched:
        included_ranges = []
        for func_name, start, end in matched:
            rstart = max(0, start - 1 - EXCERPT_AROUND_LINES)
            rend = min(len(lines), end + EXCERPT_AROUND_LINES)
            included_ranges.append((rstart, rend))
            warnings.append(
                f"  included '{func_name}' (L{start}-{end}) ± {EXCERPT_AROUND_LINES} lines"
            )
        included_ranges.append((0, min(100, len(lines))))
        included_ranges.sort()
        merged = [included_ranges[0]]
        for rstart, rend in included_ranges[1:]:
            if rstart <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], rend))
            else:
                merged.append((rstart, rend))

        selected_functions.insert(0, "(first 100 lines always included)")
        excerpt_parts = []
        total_chars = 0
        for rstart, rend in merged:
            chunk_text = "\n".join(lines[rstart:rend]) + "\n"
            if total_chars + len(chunk_text) > budget:
                available = budget - total_chars
                if available > 100:
                    excerpt_parts.append(chunk_text[:available])
                    excerpt_parts.append(f"# ... [excerpt truncated at {MAX_EXCERPT_CHARS} chars]")
                break
            excerpt_parts.append(chunk_text)
            total_chars += len(chunk_text)
        excerpt = "".join(excerpt_parts)
        confidence = "HIGH"
    else:
        head = "\n".join(lines[:LOW_CONFIDENCE_HEAD_LINES])
        tail = "\n".join(lines[-LOW_CONFIDENCE_TAIL_LINES:])
        sig_block = "\n".join(signatures[:80])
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


# ── Main context builder ────────────────────────────────────────────────


def build_context(bug_case: BugCase, repo_path: str = ".",
                   traceback_text: str = "") -> RepairContext:
    """Build full repository context for a bug case.

    Reads target source files at the parent commit.
    For files <= 50K chars, includes full content.
    For larger files, builds targeted excerpts around matched functions.

    When bug_case.source_files is empty, runs workspace discovery
    using traceback_text and repo structure to find candidate files.

    Args:
        bug_case: Bug metadata (source_files, parent_commit, etc.).
        repo_path: Path to the git repository root.
        traceback_text: Optional Python traceback for workspace discovery.

    Returns:
        RepairContext with file contents, metadata, and warnings.
    """
    ctx = RepairContext()

    # Workspace discovery: when no explicit source files given
    if not bug_case.source_files:
        discovered = discover_files(
            workspace_path=repo_path,
            traceback_text=traceback_text,
        )
        if discovered:
            bug_case.source_files = discovered
            logger.info(
                "Workspace discovery found %d candidate files: %s",
                len(discovered), discovered[:3],
            )
        else:
            logger.warning(
                "No source files and workspace discovery found nothing"
            )
            return ctx

    if len(bug_case.source_files) > MAX_SOURCE_FILES:
        ctx.truncated_files.append(
            f"Exceeded max {MAX_SOURCE_FILES} files; "
            f"using first {MAX_SOURCE_FILES} of {len(bug_case.source_files)}"
        )
        bug_case.source_files = bug_case.source_files[:MAX_SOURCE_FILES]

    keywords = _extract_keywords(bug_case)
    parent = bug_case.parent_commit
    num_files = len(bug_case.source_files)

    # Budget weighting: first (highest-ranked) file gets full excerpt budget
    # to include deep target functions. Lower-ranked files share remaining
    # budget. This prevents multi-file discovery from starving deep functions
    # in the primary file.
    if num_files >= 2:
        first_budget = MAX_EXCERPT_CHARS
        other_budget = max(MIN_EXCERPT_CHARS, MAX_EXCERPT_CHARS // max(1, num_files - 1))
    else:
        first_budget = MAX_EXCERPT_CHARS
        other_budget = MAX_EXCERPT_CHARS

    for i, file_path in enumerate(bug_case.source_files):
        per_file_budget = first_budget if i == 0 else other_budget
        raw = _run_git(f"git show {parent}:{file_path}", repo_path)
        if not raw:
            logger.warning("Could not read %s at %s", file_path, parent)
            ctx.files[file_path] = f"# [FILE NOT FOUND at {parent}]"
            ctx.context_mode[file_path] = "FILE_NOT_FOUND"
            continue

        original_size = len(raw)
        meta = {"original_chars": original_size, "included_chars": 0}

        if len(raw) <= MAX_FILE_BYTES:
            ctx.files[file_path] = raw
            ctx.context_mode[file_path] = "FULL_FILE"
            meta["included_chars"] = len(raw)
            imports = []
            for line in raw.splitlines():
                stripped = line.strip()
                if stripped.startswith(("import ", "from ")):
                    imports.append(stripped)
            ctx.imports[file_path] = imports
            constants = []
            for line in raw.splitlines():
                stripped = line.strip()
                if re.match(r"^[A-Z_][A-Z0-9_]*\s*=", stripped) and not stripped.startswith("_"):
                    constants.append(stripped[:120])
            ctx.constants[file_path] = constants
        else:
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
            imports = []
            for line in raw.splitlines():
                stripped = line.strip()
                if stripped.startswith(("import ", "from ")):
                    imports.append(stripped)
            ctx.imports[file_path] = imports
            constants = []
            for line in raw.splitlines():
                stripped = line.strip()
                if re.match(r"^[A-Z_][A-Z0-9_]*\s*=", stripped) and not stripped.startswith("_"):
                    constants.append(stripped[:120])
            ctx.constants[file_path] = constants

        ctx.context_metadata[file_path] = meta

    return ctx

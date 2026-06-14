"""Workspace discovery for repair prompts.

Given a workspace path and optional traceback text, discovers candidate
files to include in the repair context before prompt construction.

Ranking (highest to lowest priority):
1. Files referenced in traceback
2. Modules imported by failing test files
3. Nearby source files (same directory as traceback files)
4. Test files (unless traceback points there)

Preserves existing manual source_file/test_file path as fallback.
Zero Hermes dependencies. Requires git CLI or filesystem access.
"""
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

# ── Constants ────────────────────────────────────────────────────────────

MAX_DISCOVERED_FILES = 8  # cap to prevent context explosion
TRACEBACK_FILE_PATTERN = re.compile(
    r'File\s+"([^"]+)",\s+line\s+\d+'
)
TRACEBACK_FILE_PATTERN_ALT = re.compile(
    r"File\s+'([^']+)',\s+line\s+\d+"
)
IMPORT_PATTERN = re.compile(
    r'^(?:from\s+([a-zA-Z_][\w.]*)\s+import|import\s+([a-zA-Z_][\w.]*))',
    re.MULTILINE,
)
PYTHON_SUFFIX = ".py"
TEST_PREFIXES = ("test_", "test/", "tests/")


# ── Helpers ──────────────────────────────────────────────────────────────


def _run_git_ls_files(workspace_path: str) -> List[str]:
    """List all tracked files in the repo. Returns [] if not a git repo."""
    try:
        r = subprocess.run(
            ["git", "ls-files"],
            capture_output=True, text=True, timeout=15,
            cwd=workspace_path,
        )
        if r.returncode == 0:
            return [f.strip() for f in r.stdout.splitlines() if f.strip()]
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        pass
    return []


def _run_find_py_files(workspace_path: str) -> List[str]:
    """Fallback: find all .py files via filesystem scan."""
    try:
        results = []
        for root, dirs, _files in os.walk(workspace_path):
            # Skip hidden dirs and common noise
            dirs[:] = [d for d in dirs
                       if not d.startswith(".") and
                       d not in ("__pycache__", "node_modules", "venv", ".venv", "env")]
            for f in _files:
                if f.endswith(PYTHON_SUFFIX):
                    full = os.path.join(root, f)
                    rel = os.path.relpath(full, workspace_path)
                    results.append(rel)
        return sorted(results)
    except OSError:
        return []


def _list_repo_files(workspace_path: str) -> List[str]:
    """List repo files: git ls-files first, fallback to find."""
    files = _run_git_ls_files(workspace_path)
    if files:
        logger.debug("Discovered %d tracked files via git", len(files))
        return files
    logger.debug("Not a git repo, falling back to find")
    return _run_find_py_files(workspace_path)


def _extract_traceback_files(traceback_text: str) -> List[str]:
    """Extract file paths from Python traceback text.

    Matches patterns like:
      File "/path/to/file.py", line 42, in func
      File '/path/to/file.py', line 42, in func
    """
    if not traceback_text:
        return []
    matches = TRACEBACK_FILE_PATTERN.findall(traceback_text)
    matches += TRACEBACK_FILE_PATTERN_ALT.findall(traceback_text)
    # Deduplicate preserving order
    seen: Set[str] = set()
    result: List[str] = []
    for m in matches:
        if m not in seen:
            seen.add(m)
            result.append(m)
    return result


def _import_module_to_file_path(module_name: str) -> str:
    """Convert a Python module name (e.g. 'os.path') to a file path."""
    return module_name.replace(".", "/") + ".py"


def _extract_imports_from_file(file_path: str) -> List[str]:
    """Extract import statements from a Python file.

    Returns list of module names (e.g. ['os', 'collections.abc', 'math']).
    """
    if not file_path or not os.path.isfile(file_path):
        return []
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read(20000)  # Read up to 20K chars
    except (OSError, UnicodeDecodeError):
        return []
    matches = IMPORT_PATTERN.findall(content)
    module_names: List[str] = []
    for from_part, import_part in matches:
        module = from_part or import_part
        # Take the top-level package only for local files
        parts = module.split(".")
        if parts:
            module_names.append(parts[0])
    return module_names


def _is_test_file(rel_path: str) -> bool:
    """Check if a relative path looks like a test file."""
    return rel_path.startswith(TEST_PREFIXES) or "/test_" in rel_path or "/tests/" in rel_path


def _rank_files(
    all_files: List[str],
    traceback_files: List[str],
    imported_modules: List[str],
    workspace_path: str,
    explicit_source_files: Optional[List[str]] = None,
) -> List[str]:
    """Rank candidate files for repair context.

    Priority tiers:
    1. Traceback files (exact path match)
    2. Imported modules (matched against repo files)
    3. Nearby source files (same dir as traceback files, non-test)
    4. Test files (last, unless traceback points there)

    Explicit source files (from manual BugCase.source_files) get
    highest priority — they're treated as tier 0.
    """
    abs_workspace = os.path.abspath(workspace_path)
    ranked: List[str] = []
    seen: Set[str] = set()

    # Tier 0: explicit source files (manual override)
    if explicit_source_files:
        for f in explicit_source_files:
            if f not in seen:
                ranked.append(f)
                seen.add(f)

    # Normalize traceback files to relative paths
    traceback_relative: List[str] = []
    for tb_file in traceback_files:
        tb_abs = os.path.abspath(tb_file)
        try:
            rel = os.path.relpath(tb_abs, abs_workspace)
            if not rel.startswith(".."):
                traceback_relative.append(rel)
        except ValueError:
            pass

    # Tier 1: traceback files
    for rel_path in all_files:
        if rel_path in seen:
            continue
        if rel_path in traceback_relative:
            ranked.append(rel_path)
            seen.add(rel_path)

    # Also try matching traceback basenames against all files
    tb_basenames = {os.path.basename(f) for f in traceback_relative}
    for rel_path in all_files:
        if rel_path in seen:
            continue
        if os.path.basename(rel_path) in tb_basenames:
            ranked.append(rel_path)
            seen.add(rel_path)

    # Tier 2: imported modules matched to repo files
    for mod_name in imported_modules:
        # Try exact match
        mod_path = _import_module_to_file_path(mod_name)
        for rel_path in all_files:
            if rel_path in seen:
                continue
            if rel_path == mod_path or rel_path.endswith("/" + mod_path):
                ranked.append(rel_path)
                seen.add(rel_path)

    # Tier 3: nearby source files (same dir as traceback, not test)
    tb_dirs: Set[str] = set()
    for rel_path in traceback_relative:
        d = os.path.dirname(rel_path)
        if d:
            tb_dirs.add(d)
    for rel_path in all_files:
        if rel_path in seen:
            continue
        if _is_test_file(rel_path):
            continue
        rel_dir = os.path.dirname(rel_path)
        if rel_dir in tb_dirs:
            ranked.append(rel_path)
            seen.add(rel_path)

    # Tier 4: test files
    for rel_path in all_files:
        if rel_path in seen:
            continue
        if _is_test_file(rel_path):
            ranked.append(rel_path)
            seen.add(rel_path)

    return ranked[:MAX_DISCOVERED_FILES]


# ── Main discoverer ──────────────────────────────────────────────────────


def discover_files(
    workspace_path: str,
    traceback_text: str = "",
    explicit_source_files: Optional[List[str]] = None,
) -> List[str]:
    """Discover candidate files for repair context.

    Args:
        workspace_path: Path to the repository/workspace root.
        traceback_text: Python traceback text with failure details.
        explicit_source_files: Manual file paths (BugCase.source_files
            fallback). Takes highest priority.

    Returns:
        Ranked list of relative file paths suitable for repair context.
        Empty list means no files discovered (use fallback).
    """
    # If explicit files provided, normalize and return immediately
    # (they're the most reliable signal)
    abs_workspace = os.path.abspath(workspace_path)

    if explicit_source_files:
        normalized = []
        for f in explicit_source_files:
            # Resolve relative to workspace_path, not CWD
            f_abs = os.path.join(abs_workspace, f)
            try:
                rel = os.path.relpath(f_abs, abs_workspace)
                normalized.append(rel)
            except ValueError:
                normalized.append(f)
        logger.debug(
            "Using %d explicit source files (no discovery needed)",
            len(normalized),
        )
        return normalized

    # Step 1: Get all repo files
    all_files = _list_repo_files(workspace_path)
    if not all_files:
        logger.warning("No files found in workspace: %s", workspace_path)
        return []

    # Step 2: Extract traceback file references
    traceback_files = _extract_traceback_files(traceback_text)
    logger.debug(
        "Extracted %d file paths from traceback",
        len(traceback_files),
    )

    # Step 3: Extract imports from failing test files
    # Find test files mentioned in traceback or nearby
    test_files_to_scan: List[str] = []
    if traceback_files:
        for tb_file in traceback_files:
            tb_abs = os.path.abspath(tb_file)
            if _is_test_file(os.path.basename(tb_file)) and os.path.isfile(tb_abs):
                test_files_to_scan.append(tb_abs)
    # Also scan first few test-like files in the workspace
    if not test_files_to_scan:
        for rel_path in all_files:
            if _is_test_file(rel_path):
                full_path = os.path.join(abs_workspace, rel_path)
                if os.path.isfile(full_path):
                    test_files_to_scan.append(full_path)
                    if len(test_files_to_scan) >= 3:
                        break

    imported_modules: List[str] = []
    for test_file in test_files_to_scan:
        mods = _extract_imports_from_file(test_file)
        imported_modules.extend(m for m in mods if m not in imported_modules)
    logger.debug(
        "Extracted %d imported modules from %d test files",
        len(imported_modules),
        len(test_files_to_scan),
    )

    # Step 4: Rank and return
    ranked = _rank_files(
        all_files=all_files,
        traceback_files=traceback_files,
        imported_modules=imported_modules,
        workspace_path=workspace_path,
        explicit_source_files=explicit_source_files,
    )

    logger.debug(
        "Discovered %d candidate files (traceback:%d, imports:%d, total_repo:%d)",
        len(ranked),
        len(traceback_files),
        len(imported_modules),
        len(all_files),
    )
    return ranked

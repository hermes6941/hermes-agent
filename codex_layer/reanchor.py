"""Patch hunk re-anchoring — recovers excerpt-relative hunks.

CONTEXT_SELECTION_V1 shows LLMs TARGETED_EXCERPTs of large files
(>50K chars). The LLM generates ``@@`` hunk offsets relative to the
excerpt, not the actual file — causing PATCH_APPLY_FAILED.

Re-anchor searches for unique context lines in the actual file and
recomputes correct ``@@`` offsets. Pure stdlib. Zero Hermes deps.
"""
import logging, re, subprocess
from typing import Optional

logger = logging.getLogger(__name__)

# ── Data ──────────────────────────────────────────────────────────────────


class ReanchorTelemetry:
    """Telemetry counters for a re-anchor pass."""
    def __init__(self):
        self.hunks_seen = 0
        self.hunks_reanchored = 0
        self.skipped_full_file = 0
        self.skipped_ambiguous = 0
        self.skipped_no_match = 0
        self.files_with_hunks = set()

    def __str__(self):
        return (
            f"hunks_seen={self.hunks_seen} "
            f"reanchored={self.hunks_reanchored} "
            f"full_file_skip={self.skipped_full_file} "
            f"ambiguous={self.skipped_ambiguous} "
            f"no_match={self.skipped_no_match}"
        )


# ── Helpers ───────────────────────────────────────────────────────────────


def _git_show(path: str, parent_commit: str, repo_path: str) -> Optional[str]:
    """Read file content at a given commit via ``git show``."""
    try:
        r = subprocess.run(
            ["git", "show", f"{parent_commit}:{path}"],
            capture_output=True, text=True, timeout=30, cwd=repo_path,
        )
        if r.returncode == 0 and r.stdout:
            return r.stdout
    except Exception as exc:
        logger.debug("git show %s:%s failed: %s", parent_commit[:12], path, exc)
    return None


def _read_file_lines(path: str, repo_path: str) -> Optional[list[str]]:
    """Read file content from the current working tree."""
    try:
        with open(f"{repo_path}/{path}") as f:
            return f.readlines()
    except (OSError, FileNotFoundError):
        return None


_HUNK_RE = re.compile(
    r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$",
    re.MULTILINE,
)


# ── Core ──────────────────────────────────────────────────────────────────


def reanchor_patch(
    patch_text: str,
    excerpt_files: set,
    repo_path: str = ".",
    parent_commit: str = "HEAD",
    worktree_files: set = None,
) -> tuple:
    """Re-anchor hunk offsets in a unified diff.

    For each hunk targeting an ``excerpt_files`` file, extracts stable
    context lines, searches the actual file at ``parent_commit`` for an
    exact unique match, and recomputes the ``@@`` header if found.

    Args:
        patch_text: Unified diff text (from LLM).
        excerpt_files: Set of file paths shown in TARGETED_EXCERPT mode.
        repo_path: Path to git repository root.
        parent_commit: Git commit to read target files at.
        worktree_files: Optional set; if given and a file is NOT in it,
            skip (safety — prevents re-anchoring files the pipeline
            wasn't asked to touch).

    Returns:
        Tuple of (reanchored_patch_text, ReanchorTelemetry).
        On any error, returns (original_patch_text, telemetry).
    """
    telemetry = ReanchorTelemetry()

    if not patch_text or not patch_text.strip():
        return patch_text, telemetry

    # Split into per-file sections
    sections = re.split(r"^(?=diff --git )", patch_text, flags=re.MULTILINE)
    sections = [s for s in sections if s.strip()]

    reanchored_parts = []

    for section in sections:
        # Extract file path from the diff header
        file_match = re.search(r"^diff --git a/(\S+) b/\S+", section, re.MULTILINE)
        if not file_match:
            reanchored_parts.append(section)
            continue

        file_path = file_match.group(1)

        # Safety: skip if not in worktree_files (when provided)
        if worktree_files is not None and file_path not in worktree_files:
            telemetry.skipped_full_file += len(
                _HUNK_RE.findall(section)
            )
            reanchored_parts.append(section)
            continue

        # Skip FULL_FILE targets — offsets should be correct
        if file_path not in excerpt_files:
            telemetry.skipped_full_file += len(
                _HUNK_RE.findall(section)
            )
            reanchored_parts.append(section)
            continue

        # Read target file at parent commit
        target_content = _git_show(file_path, parent_commit, repo_path)
        if target_content is None:
            logger.warning(
                "reanchor: cannot read %s at %s — leaving hunk unchanged",
                file_path, parent_commit[:12],
            )
            telemetry.skipped_no_match += len(_HUNK_RE.findall(section))
            reanchored_parts.append(section)
            continue

        target_lines = target_content.splitlines(keepends=True)

        # Process each hunk in this file section
        reanchored_section = _reanchor_file_section(
            section, target_lines, file_path, telemetry,
        )
        reanchored_parts.append(reanchored_section)

    return "".join(reanchored_parts), telemetry


def _reanchor_file_section(
    section: str,
    target_lines: list,
    file_path: str,
    telemetry: ReanchorTelemetry,
) -> str:
    """Re-anchor all hunks in a single file section."""
    # Split section into pre-hunk header + hunks
    # The first part is the diff --git header up to the first @@
    header_end = re.search(r"^(?=@@)", section, re.MULTILINE)
    if not header_end:
        return section  # no hunks, nothing to do

    header_text = section[:header_end.start()]
    hunk_area = section[header_end.start():]

    # Split hunk area into individual hunks
    hunk_splits = list(re.finditer(r"^(?=@@)", hunk_area, re.MULTILINE))

    reanchored_hunks = []

    for i, split_match in enumerate(hunk_splits):
        start = split_match.start()
        end = hunk_splits[i + 1].start() if i + 1 < len(hunk_splits) else len(hunk_area)
        hunk_text = hunk_area[start:end]

        telemetry.hunks_seen += 1
        telemetry.files_with_hunks.add(file_path)
        result = _reanchor_single_hunk(hunk_text, target_lines, telemetry)
        reanchored_hunks.append(result)

    return header_text + "".join(reanchored_hunks)


def _reanchor_single_hunk(
    hunk_text: str,
    target_lines: list,
    telemetry: ReanchorTelemetry,
) -> str:
    """Re-anchor offsets for a single hunk.

    Strategy:
    1. Extract the first N lines of context (before any ``-``/``+``).
    2. Search ``target_lines`` for an exact match of just the context
       header (the function/class signature).
    3. If uniquely found, recompute the ``@@`` header.

    Using the context HEADER line (the function signature after ``@@``)
    instead of the full context lines — LLM-generated full context
    may have noise, but the function name in the ``@@`` annotation is
    reliably present in the actual file.
    """
    hunk_match = _HUNK_RE.search(hunk_text)
    if not hunk_match:
        return hunk_text  # malformed hunk

    old_start = int(hunk_match.group(1))
    old_count = int(hunk_match.group(2) or 1)
    new_start = int(hunk_match.group(3))
    new_count = int(hunk_match.group(4) or 1)
    annotation = hunk_match.group(5)  # e.g. " def func_name("

    # Extract the anchor: the annotation text (function signature)
    # This is more stable than numbered context lines
    anchor = annotation.strip() if annotation else ""

    if not anchor:
        # Fall back to first context line
        lines_after_header = hunk_text[hunk_match.end():].splitlines()
        for line in lines_after_header:
            stripped = line.strip()
            if stripped.startswith(("+", "-")):
                break
            if stripped and not stripped.startswith(("\\ ", "-- ")):
                anchor = stripped
                break

    if not anchor:
        telemetry.skipped_no_match += 1
        return hunk_text

    # Search for anchor in target file
    # Strategy: extract function/class name for reliable matching
    func_match = re.search(r"^\s*(?:async\s+)?(?:def|class)\s+(\w+)", anchor)
    if func_match:
        # Search for function/class DEFINITION (prefer over usage lines)
        func_name = func_match.group(1)
        matches = []
        for idx, tline in enumerate(target_lines, 1):
            if func_name in tline and re.search(
                rf"^\s*(?:async\s+)?(?:def|class)\s+{re.escape(func_name)}\b", tline
            ):
                matches.append(idx)
        # Fall back to any line containing the name
        if not matches:
            for idx, tline in enumerate(target_lines, 1):
                if func_name in tline:
                    matches.append(idx)
    else:
        # No function/class name — use full anchor substring
        matches = []
        for idx, tline in enumerate(target_lines, 1):
            if anchor in tline:
                matches.append(idx)

    if len(matches) == 1:
        correct_line = matches[0]
        # Check if we can reliably change only the header line
        if correct_line != old_start:
            new_hunk_header = f"@@ -{correct_line},{old_count} +{correct_line},{new_count} @@{annotation}\n"
            result = hunk_match.group(0) + hunk_text[len(hunk_match.group(0)):]
            result = hunk_text.replace(hunk_match.group(0), new_hunk_header, 1)
            telemetry.hunks_reanchored += 1
            return result
        else:
            # Already correct — count as re-anchored (no-op)
            telemetry.hunks_reanchored += 1
            return hunk_text

    elif len(matches) == 0:
        telemetry.skipped_no_match += 1
    else:
        telemetry.skipped_ambiguous += 1

    return hunk_text  # unchanged

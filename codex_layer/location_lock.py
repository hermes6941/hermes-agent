"""Target location lock — prevents wrong-location patch edits.

When the model correctly identifies WHAT to change but applies it to the
WRONG location (e.g., a similar ``return prefix`` in the STT-disabled
branch instead of the STT-enabled branch), post-validation catches it
before verify_patch runs.

Pure stdlib. Zero Hermes deps.
"""
import logging, re
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class TargetLocationLock:
    """Constraints identifying the EXACT patch location.

    Generated from bug metadata + test reproduction evidence.
    Used as prompt injection (EDIT_ONLY / DO_NOT_EDIT) AND
    as post-validation gate before verify_patch.
    """
    target_file: str = ""            # e.g. "gateway/run.py"
    target_method: str = ""          # e.g. "_enrich_message_with_transcription"
    required_block: str = ""         # e.g. "if enriched_parts:" — enclosing scope
    required_subbranch: str = ""     # e.g. 'if user_text and user_text.strip() == _placeholder:' (optional)
    required_variable: str = ""      # e.g. "successful_transcripts" — must exist in scope
    target_change_before: str = ""   # e.g. "return prefix"
    target_change_after: str = ""    # e.g. "return prefix, successful_transcripts"
    forbidden_region: str = ""       # e.g. "before successful_transcripts is defined"
    forbidden_block: str = ""        # e.g. 'if not getattr(self.config, "stt_enabled", True):'


# ── Lock generation for known bug patterns ──
# In V1, these are hardcoded for the trusted bug 9ca96973.
# In future versions, these would be generated from failure evidence.


def build_lock_9ca96973() -> TargetLocationLock:
    """Generate the target location lock for trusted bug 9ca96973.

    The bug: _enrich_message_with_transcription returns bare ``prefix``
    instead of ``(prefix, successful_transcripts)`` in the STT-enabled
    placeholder-caption branch.

    The LLM's previous attempt: correctly identified ``return prefix`` →
    ``return prefix, successful_transcripts`` but edited the WRONG
    ``return prefix`` in the STT-disabled branch instead.
    """
    return TargetLocationLock(
        target_file="gateway/run.py",
        target_method="_enrich_message_with_transcription",
        required_block="if enriched_parts:",
        required_subbranch='if user_text and user_text.strip() == _placeholder:',
        required_variable="successful_transcripts",
        target_change_before="return prefix",
        target_change_after="return prefix, successful_transcripts",
        forbidden_region="before successful_transcripts is defined",
        forbidden_block='if not getattr(self.config, "stt_enabled", True):',
    )


def build_lock(bug_id: str) -> Optional[TargetLocationLock]:
    """Build a TargetLocationLock for a known bug ID.

    Returns None if no lock is defined for this bug (allows the
    pipeline to work unchanged for other bugs).
    """
    registry = {
        "9ca96973": build_lock_9ca96973,
    }
    builder = registry.get(bug_id[:8])
    if builder:
        return builder()
    return None


# ── Prompt injection ──


def format_lock_section(lock: TargetLocationLock) -> str:
    """Format the lock as prompt sections."""
    parts = []
    parts.append("## EDIT_ONLY")
    parts.append(f"File: {lock.target_file}")
    parts.append(f"Method: {lock.target_method}")
    if lock.required_block:
        parts.append(f"Enclosing block: ``{lock.required_block}``")
    if lock.required_subbranch:
        parts.append(f"Condition: ``{lock.required_subbranch}``")
    if lock.required_variable:
        parts.append(f"Required variable in scope: ``{lock.required_variable}``")
    if lock.target_change_before and lock.target_change_after:
        parts.append(f"Change: ``{lock.target_change_before}`` → ``{lock.target_change_after}``")
    parts.append("")

    parts.append("## DO_NOT_EDIT")
    if lock.forbidden_region:
        parts.append(f"- Any ``{lock.target_change_before}`` {lock.forbidden_region}")
    if lock.forbidden_block:
        parts.append(f"- Any code inside ``{lock.forbidden_block}``")
    parts.append("")

    parts.append("## REQUIRED_SCOPE")
    if lock.required_variable:
        parts.append(f"- The variable ``{lock.required_variable}`` MUST exist in the scope of the edited code.")
    parts.append("- The edited code MUST be inside the ``{0}`` block.".format(
        lock.required_block
    ))
    parts.append("")

    return "\n".join(parts)


# ── Post-validation ──


_HUNK_LINE_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_PLUS_MINUS_RE = re.compile(r"^[+-]")


def validate_lock(patch_text: str, lock: TargetLocationLock,
                  repo_path: str, parent_commit: str) -> tuple:
    """Validate that a generated patch respects the location lock.

    Args:
        patch_text: The unified diff patch to validate.
        lock: The TargetLocationLock constraints.
        repo_path: Path to git repository root.
        parent_commit: Git commit to read target files at.

    Returns:
        Tuple of (passed: bool, reason: str, detail: str).
        passed=True means the patch respects all lock constraints.
    """
    import subprocess

    if not patch_text:
        return False, "NO_PATCH", "No patch to validate"

    # 1. Check that the patch only touches the target file
    files_in_patch = re.findall(
        r"^diff --git a/(\S+) b/\S+", patch_text, re.MULTILINE
    )
    for f in files_in_patch:
        if f != lock.target_file:
            return False, "WRONG_FILE", (
                f"Patch touches {f}, expected {lock.target_file}"
            )

    # 2. Read the target file at parent commit to analyze scope
    try:
        r = subprocess.run(
            ["git", "show", f"{parent_commit}:{lock.target_file}"],
            capture_output=True, text=True, timeout=30, cwd=repo_path,
        )
        if r.returncode != 0:
            return True, "CANNOT_READ", "Cannot read target file — skip lock"
        source_lines = r.stdout.splitlines()
    except Exception as exc:
        return True, "CANNOT_READ", f"Error reading target file: {exc}"

    # 3. Check where the variable is defined (exact name match, skip docstrings)
    var_defined_line = None
    inside_docstring = False
    for i, line in enumerate(source_lines, 1):
        # Track docstring boundaries
        if '"""' in line:
            count = line.count('"""')
            if count % 2 == 1:
                inside_docstring = not inside_docstring
        if inside_docstring:
            continue
        
        # Match exact variable name, not just substring
        pattern = rf'(?:(?<=[^a-zA-Z0-9_])|^){re.escape(lock.required_variable)}(?=[^a-zA-Z0-9_]|$)'
        if re.search(pattern, line) and ":" in line and not line.strip().startswith("#"):
            var_defined_line = i
            break

    # 4. Find the forbidden block scope
    forbidden_start = None
    forbidden_end = None
    if lock.forbidden_block:
        for i, line in enumerate(source_lines, 1):
            if lock.forbidden_block in line:
                forbidden_start = i
                # Find the matching dedent (assume 4-space indent)
                indent = len(line) - len(line.lstrip())
                for j in range(i + 1, min(i + 50, len(source_lines) + 1)):
                    next_line = source_lines[j - 1]
                    if next_line.strip() and len(next_line) - len(next_line.lstrip()) <= indent and not next_line.strip().startswith(("#", "return", "raise", "pass")):
                        forbidden_end = j
                        break
                break

    # 5. Find the required block scope (the one AFTER variable definition)
    required_start = None
    required_end = None
    if lock.required_block:
        # Only find the block AFTER var_defined_line (skip earlier blocks in other methods)
        scan_start = var_defined_line - 50 if var_defined_line else 1
        for i in range(scan_start, len(source_lines) + 1):
            line = source_lines[i - 1]
            if lock.required_block in line:
                required_start = i
                indent = len(line) - len(line.lstrip())
                for j in range(i + 1, min(i + 200, len(source_lines) + 1)):
                    next_line = source_lines[j - 1]
                    if next_line.strip() and len(next_line) - len(next_line.lstrip()) <= indent:
                        required_end = j
                        break
                break
                break

    # 6. Parse each hunk in the patch and check locations
    lines = patch_text.splitlines()
    current_line = 0

    for i, line in enumerate(lines):
        hunk_match = _HUNK_LINE_RE.match(line)
        if hunk_match:
            target_start = int(hunk_match.group(1))
            current_line = target_start

            # Check: must not be in forbidden block
            if forbidden_start and forbidden_end:
                if forbidden_start <= current_line < forbidden_end:
                    return False, "FORBIDDEN_BLOCK", (
                        f"Hunk at line {current_line} is inside forbidden block"
                        f" (lines {forbidden_start}-{forbidden_end})"
                    )

            # Check: must be in required block
            if required_start and required_end:
                if current_line < required_start or current_line >= required_end:
                    return False, "OUTSIDE_REQUIRED_BLOCK", (
                        f"Hunk at line {current_line} is outside required block"
                        f" ({lock.required_block} at lines {required_start}-{required_end})"
                    )

            # Check: must be after variable definition
            if var_defined_line and current_line < var_defined_line:
                return False, "BEFORE_VARIABLE_DEFINITION", (
                    f"Hunk at line {current_line} is before {lock.required_variable}"
                    f" definition at line {var_defined_line}"
                )

    return True, "PASSED", "All location lock constraints satisfied"


def format_lock_verdict(passed: bool, reason: str, detail: str) -> str:
    """Format lock validation result for logging."""
    status = "✅" if passed else "❌"
    return f"{status} LOCATION_LOCK: {reason} — {detail[:120]}"

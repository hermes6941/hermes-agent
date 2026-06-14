"""Repair brief builder — compact invariant-focused brief for target bugs.

Zero Hermes dependencies. Uses stdlib + codex_layer context modules.
"""
import re
from dataclasses import dataclass, field
from typing import Optional

from codex_layer.context import BugCase, _run_git, _extract_keywords, _get_function_ranges


# ── Edit section detection ───────────────────────────────────────────────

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


def _get_function_source(file_path: str, parent: str, target_names: list,
                         repo_path: str) -> dict:
    raw = _run_git(f"git show {parent}:{file_path}", repo_path)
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


def build_repair_brief(bug_case: BugCase, repo_path: str = ".",
                       auto_constraints: dict = None,
                       brief_targets: set = None) -> str:
    """Build a compact invariant-focused repair brief.

    Args:
        bug_case: Bug metadata.
        repo_path: Path to git repository root.
        auto_constraints: Optional dict of file_path -> ExtractedConstraints.
        brief_targets: Optional set of bug IDs that should use brief.
                       If None, brief is built for all bugs.

    Returns:
        Repair brief string, or empty string if no target functions found.
    """
    # If brief_targets is provided, only build for matching bugs
    if brief_targets is not None and bug_case.bug_id not in brief_targets:
        return ""

    bid = bug_case.bug_id
    parent = bug_case.parent_commit
    keywords = _extract_keywords(bug_case)

    all_targets = set()
    source = {}
    for fp in bug_case.source_files:
        raw = _run_git(f"git show {parent}:{fp}", repo_path)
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

    scored = []
    for key in source:
        if "_lines" in key:
            continue
        # Score by keyword match count
        lower = source[key].lower()
        score = sum(1 for k in keywords if k.lower() in lower)
        scored.append((score, key, source[key]))
    scored.sort(key=lambda x: -x[0])
    top = scored[:5]

    parts = []
    parts.append("## Repair Brief")

    parts.append(f"### Bug #{bid}")
    parts.append(f"Fix intent: {bug_case.commit_message}")
    if bug_case.error_message:
        parts.append(f"Error: {bug_case.error_message[:200]}")
    parts.append("")

    parts.append("### RELEVANT FUNCTIONS")
    for score, key, fn_source in top:
        fp_name, fn = key.split(":", 1)
        lines_info = source.get(f"{key}_lines", "")
        parts.append(f"- {fn} ({fp_name}, {lines_info})")
    parts.append("")

    # Edit sections
    if top:
        parts.append("### EDIT SECTIONS (detected)")
        for score, key, fn_source in top:
            fp_name, fn = key.split(":", 1)
            sections = _detect_edit_sections(fn_source)
            parts.append(f"  {fn}: likely edit at {', '.join(sections)}")
        parts.append("")

    # Auto constraints
    if auto_constraints:
        parts.append("### AUTO CONSTRAINTS")
        for fp, c in auto_constraints.items():
            if c.target_function:
                parts.append(f"**TARGET_FUNCTION_LOCK for {fp}**: {c.target_function}")
            if c.forbidden_functions:
                parts.append(f"**FORBIDDEN_FUNCTIONS for {fp}**: {', '.join(c.forbidden_functions)}")
            if c.invariant:
                parts.append(f"**MISSING_INVARIANT**: {c.invariant}")
        parts.append("")

    return "\n".join(parts)

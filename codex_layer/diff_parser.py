"""Diff parser and structured edit materializer.

Handles two modes:
1. parse_diff() — extract unified diff from LLM output (existing).
2. materialize_edit() — take structured edit intent -> produce valid unified diff.
"""
import difflib
import os
import re
from dataclasses import dataclass
from typing import List, Optional

_DIFF_START_RE = re.compile(r"^diff --git ", re.MULTILINE)


def parse_diff(llm_output: str) -> str:
    block_match = re.search(
        r"```(?:diff)?\s*\n(.*?)(?:\n```|$)", llm_output, re.DOTALL,
    )
    if block_match:
        candidate = block_match.group(1).strip()
        if _DIFF_START_RE.search(candidate):
            return candidate
    match = _DIFF_START_RE.search(llm_output)
    if match:
        return llm_output[match.start():].strip()
    return ""


def validate_diff_syntax(diff_text: str) -> bool:
    if not diff_text or not diff_text.strip():
        return False
    if not _DIFF_START_RE.search(diff_text):
        return False
    if not re.search(r"^@@ -\d+", diff_text, re.MULTILINE):
        return False
    return True


INSERT_BEFORE = "insert_before"
INSERT_AFTER = "insert_after"
REPLACE = "replace"


@dataclass
class EditIntent:
    file: str = ""
    operation: str = ""
    anchor: str = ""
    target_function: str = ""
    new_code: str = ""

    def is_valid(self) -> bool:
        return bool(self.file and self.operation and self.new_code)


def _normalize(s: str) -> str:
    return re.sub(r'\s+', ' ', s.strip())


def _find_anchor_line(lines: List[str], anchor: str,
                       target_function: str = "") -> Optional[int]:
    if not anchor:
        return None

    # Determine function scope if target_function is provided
    fn_start = None
    fn_end = None
    if target_function:
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("def ") and target_function in stripped:
                fn_start = i
                break
        if fn_start is not None:
            # Find function end: next top-level def/class or end of file
            for i in range(fn_start + 1, len(lines)):
                if lines[i].strip().startswith(("def ", "class ")) and not lines[i].startswith((" ", "\t")):
                    fn_end = i
                    break
            if fn_end is None:
                fn_end = len(lines)

    # Helper to check if a line is within the target function scope
    def in_scope(line_idx: int) -> bool:
        if fn_start is None:
            return True  # No scope restriction
        return fn_start <= line_idx < (fn_end or len(lines))

    # Try multi-line anchor first (most specific)
    anchor_lines_list = anchor.split("\n")
    if len(anchor_lines_list) > 1:
        first_line = anchor_lines_list[0].strip()
        for i, line in enumerate(lines):
            if first_line in line.strip() and in_scope(i):
                all_match = True
                for j, al in enumerate(anchor_lines_list[1:], 1):
                    if i + j >= len(lines) or al.strip() not in lines[i + j].strip():
                        all_match = False
                        break
                if all_match and in_scope(i + len(anchor_lines_list) - 1):
                    return i

    # Single-line anchor: find matches within scope
    norm_anchor = _normalize(anchor)
    matches = []
    for i, line in enumerate(lines):
        if norm_anchor in _normalize(line) and in_scope(i):
            matches.append(i)
    if not matches:
        stripped = anchor.strip()
        for i, line in enumerate(lines):
            if stripped in line.strip() and in_scope(i):
                matches.append(i)

    if len(matches) == 1:
        return matches[0]
    elif len(matches) > 1:
        # Multiple matches in scope: return the LAST one
        # (most likely the final return/raise in the function)
        return matches[-1]
    return None


def materialize_edit(file_path: str, intent: EditIntent,
                     repo_path: str = "") -> str:
    if not intent.is_valid():
        return ""
    if not os.path.isfile(file_path):
        return ""
    with open(file_path) as f:
        original = f.read()
    lines = original.splitlines(keepends=True)
    anchor_idx = _find_anchor_line(lines, intent.anchor, intent.target_function)
    if anchor_idx is None:
        return ""
    new_lines = list(lines)
    if intent.operation == INSERT_BEFORE:
        insert_lines = intent.new_code.splitlines(keepends=True)
        new_lines[anchor_idx:anchor_idx] = insert_lines
    elif intent.operation == INSERT_AFTER:
        insert_lines = intent.new_code.splitlines(keepends=True)
        new_lines[anchor_idx + 1:anchor_idx + 1] = insert_lines
    elif intent.operation == REPLACE:
        new_lines[anchor_idx] = intent.new_code
        if not intent.new_code.endswith("\n"):
            new_lines[anchor_idx] += "\n"
    else:
        return ""
    new_text = "".join(new_lines)
    old_lines = original.splitlines(keepends=True)
    new_lines_final = new_text.splitlines(keepends=True)
    if repo_path:
        diff_path = os.path.relpath(file_path, repo_path)
    else:
        diff_path = file_path
    diff_lines = list(difflib.unified_diff(
        old_lines, new_lines_final,
        fromfile=f"a/{diff_path}", tofile=f"b/{diff_path}",
        n=3,
    ))
    diff_text = "".join(diff_lines)
    if diff_text and not diff_text.startswith("diff --git"):
        diff_text = f"diff --git a/{diff_path} b/{diff_path}\n" + diff_text
    return diff_text


def extract_edit_intent(llm_output: str) -> Optional[EditIntent]:
    """Extract structured EditIntent from LLM output.

    Handles multi-line anchors that may contain blank lines by
    parsing field by field position rather than line-by-line.
    """
    start_marker = "EDIT_INTENT:"
    start_idx = llm_output.find(start_marker)
    if start_idx < 0:
        return None

    block = llm_output[start_idx + len(start_marker):].strip()
    intent = EditIntent()

    keys = ["file:", "operation:", "anchor:", "target_function:", "new_code:"]
    positions = []
    for key in keys:
        idx = block.find(key)
        if idx >= 0:
            positions.append((idx, key))

    if len(positions) < 4:
        return None  # Missing required fields

    positions.sort()

    for i, (pos, key) in enumerate(positions):
        value_start = pos + len(key)
        if i + 1 < len(positions):
            value_end = positions[i + 1][0]
        else:
            value_end = len(block)

        value = block[value_start:value_end].strip()
        key_name = key.rstrip(":")

        if key_name == "file":
            intent.file = value
        elif key_name == "operation":
            intent.operation = value
        elif key_name == "anchor":
            intent.anchor = value
        elif key_name == "target_function":
            intent.target_function = value
        elif key_name == "new_code":
            intent.new_code = value

    return intent

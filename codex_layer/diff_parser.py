"""Diff parser and structured edit materializer.

Handles two modes:
1. parse_diff() — extract unified diff from LLM output (existing).
2. materialize_edit() — take structured edit intent -> produce valid unified diff.

Supports multiple operations in one intent for multi-hunk patches.
"""
import difflib
import os
import re
from dataclasses import dataclass, field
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
class EditOperation:
    """A single edit operation within an EditIntent."""
    operation: str = ""  # insert_before | insert_after | replace
    anchor: str = ""
    new_code: str = ""

    def is_valid(self) -> bool:
        return bool(self.operation and self.new_code)


@dataclass
class EditIntent:
    """Structured edit intent with one or more operations.

    Supports both:
    - Single operation (backward compat): uses old operation/anchor/new_code fields
    - Multiple operations: uses operations list
    """
    file: str = ""
    target_function: str = ""
    # Single operation fields (backward compat)
    operation: str = ""
    anchor: str = ""
    new_code: str = ""
    # Multiple operations
    operations: List[EditOperation] = field(default_factory=list)

    def is_valid(self) -> bool:
        if not self.file:
            return False
        if self.operations:
            return all(op.is_valid() for op in self.operations)
        return bool(self.operation and self.new_code)

    def get_operations(self) -> List[EditOperation]:
        """Return all operations (converting single format if needed)."""
        if self.operations:
            return self.operations
        if self.operation and self.new_code:
            return [EditOperation(
                operation=self.operation,
                anchor=self.anchor,
                new_code=self.new_code,
            )]
        return []


def _normalize(s: str) -> str:
    return re.sub(r'\s+', ' ', s.strip())


def _find_anchor_line(lines: List[str], anchor: str,
                       target_function: str = "") -> Optional[int]:
    if not anchor:
        return None
    fn_start = None
    fn_end = None
    if target_function:
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("def ") and target_function in stripped:
                fn_start = i
                break
        if fn_start is not None:
            for i in range(fn_start + 1, len(lines)):
                if lines[i].strip().startswith(("def ", "class ")) and not lines[i].startswith((" ", "\t")):
                    fn_end = i
                    break
            if fn_end is None:
                fn_end = len(lines)

    def in_scope(line_idx: int) -> bool:
        if fn_start is None:
            return True
        return fn_start <= line_idx < (fn_end or len(lines))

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
        return matches[-1]
    return None


def _apply_operation(lines: List[str], op: EditOperation,
                     target_function: str) -> tuple:
    """Apply one edit operation to a list of lines.

    Returns (new_lines, anchor_found) tuple.
    """
    anchor_idx = _find_anchor_line(lines, op.anchor, target_function)
    if anchor_idx is None:
        return lines, False

    new_lines = list(lines)

    if op.operation == INSERT_BEFORE:
        insert_lines = op.new_code.splitlines(keepends=True)
        new_lines[anchor_idx:anchor_idx] = insert_lines
    elif op.operation == INSERT_AFTER:
        insert_lines = op.new_code.splitlines(keepends=True)
        new_lines[anchor_idx + 1:anchor_idx + 1] = insert_lines
    elif op.operation == REPLACE:
        new_lines[anchor_idx] = op.new_code
        if not op.new_code.endswith("\n"):
            new_lines[anchor_idx] += "\n"
    else:
        return lines, False

    return new_lines, True


def materialize_edit(file_path: str, intent: EditIntent,
                     repo_path: str = "") -> str:
    """Materialize structured edit intent into a valid unified diff.

    Applies all operations sequentially, then generates one unified diff
    with correct hunk headers via Python difflib.
    """
    if not intent.is_valid():
        return ""
    if not os.path.isfile(file_path):
        return ""

    with open(file_path) as f:
        original = f.read()

    lines = original.splitlines(keepends=True)
    operations = intent.get_operations()

    if not operations:
        return ""

    # Apply all operations sequentially on the same buffer
    current_lines = list(lines)
    for op in operations:
        current_lines, found = _apply_operation(
            current_lines, op, intent.target_function,
        )
        if not found:
            return ""  # Any failed operation -> abort

    # Generate unified diff from original -> final
    new_text = "".join(current_lines)
    old_split = original.splitlines(keepends=True)
    new_split = new_text.splitlines(keepends=True)

    if repo_path:
        diff_path = os.path.relpath(file_path, repo_path)
    else:
        diff_path = file_path

    diff_lines = list(difflib.unified_diff(
        old_split, new_split,
        fromfile=f"a/{diff_path}", tofile=f"b/{diff_path}",
        n=3,
    ))
    diff_text = "".join(diff_lines)
    if diff_text and not diff_text.startswith("diff --git"):
        diff_text = f"diff --git a/{diff_path} b/{diff_path}\n" + diff_text
    return diff_text


def extract_edit_intent(llm_output: str) -> Optional[EditIntent]:
    """Extract structured EditIntent from LLM output.

    Handles both:
    - New format: file, target_function, operations: list of {op, anchor, code}
    - Old format: file, operation, anchor, new_code
    """
    start_marker = "EDIT_INTENT:"
    start_idx = llm_output.find(start_marker)
    if start_idx < 0:
        return None

    block = llm_output[start_idx + len(start_marker):].strip()
    intent = EditIntent()

    # Detect format: look for "operations:" key
    has_operations = "operations:" in block.lower()

    if has_operations:
        # New format: parse operations as list
        # Format: file:\n  target_function:\n  operations:\n    - operation:\n      anchor:\n      new_code:\n    - ...
        intent.file = _parse_field(block, "file:")
        intent.target_function = _parse_field(block, "target_function:")
        
        ops_block = _extract_ops_block(block)
        if ops_block:
            # Split on YAML list markers (lines starting with "  - "),
            # then normalize each block to have clean key: value lines
            op_blocks = re.split(r'\n\s*-\s*', ops_block)
            for ob in op_blocks:
                ob = ob.strip()
                if not ob:
                    continue
                # Each block may start with "operation:" or already be clean.
                # If it has a YAML list marker prefix, remove it.
                lines = ob.split("\n")
                clean_lines = []
                for line in lines:
                    stripped = line.strip()
                    if stripped.startswith("- "):
                        stripped = stripped[2:].strip()
                    clean_lines.append(stripped)
                clean_text = "\n".join(clean_lines)
                
                op = _parse_field(clean_text, "operation:",)
                anchor = _parse_field(clean_text, "anchor:",)
                new_code = _parse_field(clean_text, "new_code:",)
                if op:
                    intent.operations.append(EditOperation(
                        operation=op,
                        anchor=anchor,
                        new_code=new_code,
                    ))
    else:
        # Old format: single operation
        intent.file = _parse_field(block, "file:")
        intent.operation = _parse_field(block, "operation:", "insert_before")
        intent.anchor = _parse_field(block, "anchor:", "")
        intent.target_function = _parse_field(block, "target_function:", "")
        intent.new_code = _parse_field(block, "new_code:", "")

    return intent


def _parse_field(block: str, key: str, default: str = "") -> str:
    """Parse a single field value from a key: value pair.

    Handles both:
      operation: insert_before
      - operation: insert_before
    """
    key_lower = key.lower()
    for line in block.split("\n"):
        stripped = line.strip()
        # Remove leading list marker if present
        if stripped.startswith("- "):
            stripped = stripped[2:].strip()
        if stripped.lower().startswith(key_lower):
            return stripped[len(key):].strip()
    return default


def _extract_ops_block(block: str) -> str:
    """Extract the operations block from an EDIT_INTENT."""
    for line in block.split("\n"):
        if line.strip().lower().startswith("operations:"):
            idx = block.lower().find("operations:")
            if idx >= 0:
                return block[idx + len("operations:"):].strip()
    return ""

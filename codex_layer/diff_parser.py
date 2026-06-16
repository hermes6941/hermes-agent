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
CONDITION_EDIT = "condition_edit"


@dataclass
class EditOperation:
    """A single edit operation within an EditIntent."""
    operation: str = ""  # insert_before | insert_after | replace | condition_edit
    anchor: str = ""
    new_code: str = ""
    # condition_edit fields
    old_condition: str = ""
    new_condition: str = ""

    def is_valid(self) -> bool:
        if self.operation == CONDITION_EDIT:
            return bool(self.anchor and self.old_condition and self.new_condition)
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
    # condition_edit single-operation fields
    old_condition: str = ""
    new_condition: str = ""
    # Multiple operations
    operations: List[EditOperation] = field(default_factory=list)

    def is_valid(self) -> bool:
        if not self.file:
            return False
        if self.operations:
            return all(op.is_valid() for op in self.operations)
        if self.operation == CONDITION_EDIT:
            return bool(self.anchor and self.old_condition and self.new_condition)
        return bool(self.operation and self.new_code)

    def get_operations(self) -> List[EditOperation]:
        """Return all operations (converting single format if needed)."""
        if self.operations:
            return self.operations
        if self.operation == CONDITION_EDIT:
            return [EditOperation(
                operation=self.operation,
                anchor=self.anchor,
                old_condition=self.old_condition,
                new_condition=self.new_condition,
            )]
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

    # If anchor is too generic (2 words or fewer) and target_function is set,
    # auto-resolve to the function definition line.
    if anchor and target_function and len(anchor.strip().split()) <= 2:
        # Try to match just the function signature line
        if fn_start is not None:
            return fn_start
        # Fallback: search for def target_function
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("def ") and target_function in stripped:
                return i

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


def _normalize_indent(code_text: str, target_indent: int) -> str:
    """Normalize replacement indentation to match target_indent while
    preserving relative nested indentation.

    Algorithm:
    1. Compute replacement_base_indent from first non-empty line.
    2. For each non-empty line: final_indent = target_indent + (line_indent - base_indent)
    3. Preserve blank lines unchanged.
    """
    lines = code_text.splitlines(keepends=True)
    base_indent = None
    for line in lines:
        stripped = line.strip()
        if stripped:
            base_indent = len(line) - len(line.lstrip())
            break
    if base_indent is None:
        return code_text  # all blank — return unchanged

    result = []
    for line in lines:
        if not line.strip():
            result.append(line)  # blank line — preserve as-is
        else:
            current_indent = len(line) - len(line.lstrip())
            relative_indent = max(current_indent - base_indent, 0)
            final_indent = target_indent + relative_indent
            result.append(" " * final_indent + line.lstrip())
    return "".join(result)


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
        # Normalize replacement indentation to anchor's level
        anchor_indent = len(lines[anchor_idx]) - len(lines[anchor_idx].lstrip())
        replacement = _normalize_indent(op.new_code, anchor_indent)
        new_lines[anchor_idx] = replacement
        if not replacement.endswith("\n"):
            new_lines[anchor_idx] += "\n"
        # If new_code is multi-line, the anchor was a block header (e.g. def)
        # Remove old body lines (more indented than anchor) after replacement
        if "\n" in replacement.rstrip("\n"):
            remove_end = anchor_idx + 1
            while remove_end < len(new_lines):
                stripped = new_lines[remove_end]
                if not stripped.strip():
                    remove_end += 1
                    continue
                line_indent = len(stripped) - len(stripped.lstrip())
                if line_indent > anchor_indent:
                    remove_end += 1
                else:
                    break
            del new_lines[anchor_idx + 1:remove_end]
    elif op.operation == CONDITION_EDIT:
        # Replace only the condition expression in the anchor line.
        # Preserve everything else (indentation, body, surrounding code).
        # Search across all anchor lines for the condition expression.
        anchor_line = new_lines[anchor_idx]
        if op.old_condition in anchor_line:
            new_lines[anchor_idx] = anchor_line.replace(
                op.old_condition, op.new_condition, 1
            )
        else:
            # Multi-line anchor: check subsequent lines
            found = False
            for offset in range(1, min(5, len(new_lines) - anchor_idx)):
                check_line = new_lines[anchor_idx + offset]
                if op.old_condition in check_line:
                    new_lines[anchor_idx + offset] = check_line.replace(
                        op.old_condition, op.new_condition, 1
                    )
                    found = True
                    break
            if not found:
                return lines, False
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
                
                op = _parse_field(clean_text, "operation:",).strip()
                anchor = _parse_field(clean_text, "anchor:",).strip()
                new_code = _collect_multiline(clean_text, "new_code:")
                if op:
                    intent.operations.append(EditOperation(
                        operation=op,
                        anchor=anchor,
                        new_code=new_code,
                    ))
    else:
        # Old format: single operation
        intent.file = _parse_field(block, "file:").strip()
        intent.operation = _parse_field(block, "operation:", "insert_before").strip()
        intent.anchor = _parse_field(block, "anchor:", "").strip()
        intent.target_function = _parse_field(block, "target_function:", "").strip()
        intent.new_code = _collect_multiline(block, "new_code:")

    return intent


def extract_all_edit_intents(llm_output: str) -> list:
    """Extract ALL structured EditIntent blocks from LLM output.

    Handles multiple EDIT_INTENT: blocks separated by blank lines
    (one per file for multi-file patches).

    Returns list of EditIntent objects, one per EDIT_INTENT: block.
    Returns empty list if none found.
    """
    start_marker = "EDIT_INTENT:"
    results = []
    remaining = llm_output
    while True:
        idx = remaining.find(start_marker)
        if idx < 0:
            break
        # Extract this block: from start_marker to next EDIT_INTENT: or end
        block_start = idx + len(start_marker)
        next_idx = remaining.find(start_marker, block_start)
        if next_idx < 0:
            block = remaining[idx:]
        else:
            block = remaining[idx:next_idx]
        
        intent = _parse_single_intent(block)
        if intent and intent.is_valid():
            results.append(intent)
        
        if next_idx < 0:
            break
        remaining = remaining[next_idx:]
    return results


def _parse_single_intent(block: str) -> Optional[EditIntent]:
    """Parse a single EDIT_INTENT block (may start with or without marker)."""
    if not block.strip():
        return None
    # Remove the marker if present
    text = block.strip()
    if text.startswith("EDIT_INTENT:"):
        text = text[len("EDIT_INTENT:"):].strip()
    intent = EditIntent()
    
    has_operations = "operations:" in text.lower()
    
    if has_operations:
        intent.file = _parse_field(text, "file:")
        intent.target_function = _parse_field(text, "target_function:")
        ops_block = _extract_ops_block(text)
        if ops_block:
            op_blocks = re.split(r'\n\s*-\s*', ops_block)
            for ob in op_blocks:
                ob = ob.strip()
                if not ob:
                    continue
                lines = ob.split("\n")
                clean_lines = []
                for line in lines:
                    stripped = line.strip()
                    if stripped.startswith("- "):
                        stripped = stripped[2:].strip()
                    clean_lines.append(stripped)
                clean_text = "\n".join(clean_lines)
                op = _parse_field(clean_text, "operation:",).strip()
                anchor = _parse_field(clean_text, "anchor:",).strip()
                new_code = _collect_multiline(clean_text, "new_code:")
                if op:
                    intent.operations.append(EditOperation(
                        operation=op, anchor=anchor, new_code=new_code,
                    ))
    else:
        intent.file = _parse_field(text, "file:").strip()
        intent.operation = _parse_field(text, "operation:", "insert_before").strip()
        intent.anchor = _parse_field(text, "anchor:", "").strip()
        intent.target_function = _parse_field(text, "target_function:", "").strip()
        intent.new_code = _collect_multiline(text, "new_code:")
    
    return intent


def _parse_field(block: str, key: str, default: str = "") -> str:
    """Parse a single field value from a key: value pair.

    Handles both:
      operation: insert_before
      - operation: insert_before

    Leading whitespace in the value is preserved (important for code indentation).
    Exactly one space separator (the space between 'key:' and 'value') is stripped.
    Callers should .strip() the result if they expect clean keyword/name values.
    """
    key_lower = key.lower()
    for line in block.split("\n"):
        stripped = line.strip()
        # Remove leading list marker if present
        if stripped.startswith("- "):
            stripped = stripped[2:].strip()
        if stripped.lower().startswith(key_lower):
            raw = stripped[len(key):]
            # Remove exactly one space separator if present
            if raw.startswith(" "):
                raw = raw[1:]
            return raw
    return default


def _extract_ops_block(block: str) -> str:
    """Extract the operations block from an EDIT_INTENT."""
    for line in block.split("\n"):
        if line.strip().lower().startswith("operations:"):
            idx = block.lower().find("operations:")
            if idx >= 0:
                return block[idx + len("operations:"):].strip()
    return ""


def _collect_multiline(block: str, key: str) -> str:
    """Collect a field value that may span multiple indented lines.

    After the 'key: value' line, subsequent lines with deeper indentation
    are captured as continuation. Stops at blank line or non-indented line.

    Example:
        new_code: def divide(a, b):
            if b == 0:
                return None
            return a / b
    """
    key_lower = key.lower()
    lines = block.split("\n")
    result_lines = []
    collecting = False
    field_indent = 0

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("- "):
            stripped = stripped[2:].strip()

        if not collecting:
            if stripped.lower().startswith(key_lower):
                raw = stripped[len(key):]
                if raw.startswith(" "):
                    raw = raw[1:]
                if raw:
                    result_lines.append(raw)
                collecting = True
                field_indent = len(line) - len(line.lstrip())
        else:
            if not line.strip():
                break  # blank line = end
            if len(line) - len(line.lstrip()) > field_indent:
                result_lines.append(line.rstrip("\n"))
            else:
                break

    return "\n".join(result_lines) if result_lines else ""

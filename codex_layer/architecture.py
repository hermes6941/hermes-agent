#!/usr/bin/env python3
"""Fast architecture context extraction for repair prompts.

Single-pass line-by-line analysis targeting specific functions.
No full AST — regex-based for speed with large files.

Extracts:
  - Call chains (caller → callee for target functions)
  - Callback wiring (attribute assignments matching patterns)
  - State flow (self.X read/write for relevant attributes)
  - Context slice (source code of target chain only)
"""
import re
from collections import defaultdict

# ── Pattern compilation ─────────────────────────────────────────────────

_DEF_RE = re.compile(r'^(\s*)(?:async\s+)?(?:def |class )(\w+)')
_CALL_RE = re.compile(r'(?:\bself\.)?(\w+)\s*\(')
_CALLBACK_SET_RE = re.compile(
    r'(\._(\w+))\s*=\s*(?:(?:self\.)?(\w+)|lambda)'
)
_ATTR_RE = re.compile(r'self\._?(\w+)')


def _find_function_ranges(source: str) -> dict:
    lines = source.splitlines()
    ranges = {}
    current_name = None
    current_start = 0
    current_indent = 0
    for i, line in enumerate(lines, 1):
        m = _DEF_RE.match(line)
        if m:
            indent = len(m.group(1))
            if indent <= 4:
                if current_name:
                    ranges[current_name] = (current_start, i - 1)
                current_name = m.group(2)
                current_start = i
                current_indent = indent
    if current_name:
        ranges[current_name] = (current_start, len(lines))
    return ranges


def _find_calls_in_range(source: str, start: int, end: int) -> list:
    lines = source.splitlines()
    callees = set()
    for line in lines[start - 1:end]:
        for m in _CALL_RE.finditer(line):
            name = m.group(1)
            if name not in {'if', 'for', 'while', 'with', 'not', 'and', 'or',
                            'in', 'is', 'assert', 'raise', 'return', 'yield',
                            'print', 'len', 'str', 'int', 'list', 'dict',
                            'set', 'type', 'isinstance', 'hasattr', 'getattr',
                            'setattr', 'open', 'range', 'enumerate', 'zip',
                            'map', 'filter', 'super', 'property',
                            'Exception', 'KeyError', 'TypeError', 'ValueError',
                            'ImportError', 'OSError', 'RuntimeError'}:
                callees.add(name)
    return sorted(callees)


def _find_callback_assignments(source: str) -> list:
    results = []
    for i, line in enumerate(source.splitlines(), 1):
        stripped = line.strip()
        if '=' not in stripped:
            continue
        if '_callback' in stripped.lower() or '_getter' in stripped.lower() or '_handler' in stripped.lower():
            m = _CALLBACK_SET_RE.search(stripped)
            if m:
                results.append((stripped[:120], i))
    return results


def _find_attr_usage(source: str, target_attrs: set) -> dict:
    result = defaultdict(list)
    for i, line in enumerate(source.splitlines(), 1):
        for m in _ATTR_RE.finditer(line):
            attr = f"_{m.group(1)}"
            if attr in target_attrs:
                result[attr].append((line.strip()[:100], i))
    return result


def extract_architecture(file_contents: dict, target_functions: list) -> dict:
    """Fast architecture extraction.

    Args:
        file_contents: {file_path: source_string}
        target_functions: list of function names to analyze

    Returns:
        dict with call_chains, callback_map, state_propagation, context_slice
    """
    target_set = set(target_functions)
    fn_ranges = {}
    for fp, source in file_contents.items():
        label = fp.split("/")[-1]
        ranges = _find_function_ranges(source)
        for name, (start, end) in ranges.items():
            fn_ranges[name] = (start, end, label)

    seen_chains = set()
    call_chains = []
    all_callees = set()
    for fp, source in file_contents.items():
        for fn_name in target_set:
            if fn_name in fn_ranges:
                start, end, label = fn_ranges[fn_name]
                callees = _find_calls_in_range(source, start, end)
                known_callees = [c for c in callees if c in fn_ranges and c != fn_name]
                all_callees.update(known_callees)
                chain_key = (fn_name, label)
                if chain_key not in seen_chains:
                    seen_chains.add(chain_key)
                    call_chains.append((fn_name, known_callees, label))
            elif fn_name in source:
                pass

    for fp, source in file_contents.items():
        for fn_name in target_set:
            callers = []
            for other_fn, (start, end, label) in fn_ranges.items():
                if other_fn == fn_name:
                    continue
                lines = source.splitlines()
                for line in lines[start - 1:end]:
                    if f'{fn_name}(' in line:
                        callers.append(other_fn)
                        break
            if callers:
                for idx, entry in enumerate(call_chains):
                    if entry[0] == fn_name:
                        call_chains[idx] = (fn_name, entry[1], entry[2], callers[:10])
                        break

    callback_map = []
    for fp, source in file_contents.items():
        label = fp.split("/")[-1]
        cb = _find_callback_assignments(source)
        callback_map.extend((text, label, line_num) for text, line_num in cb)

    target_attrs = set()
    for fp, source in file_contents.items():
        for fn_name in target_set:
            if fn_name in fn_ranges:
                start, end, _ = fn_ranges[fn_name]
                lines = source.splitlines()
                for line in lines[start - 1:end]:
                    for m in _ATTR_RE.finditer(line):
                        target_attrs.add(f"_{m.group(1)}")

    state_prop = {}
    for fp, source in file_contents.items():
        label = fp.split("/")[-1]
        usages = _find_attr_usage(source, target_attrs)
        for attr, locations in usages.items():
            if attr not in state_prop:
                state_prop[attr] = []
            for text, ln in locations:
                state_prop[attr].append((text, label, ln))

    context_slice = {}
    for fp, source in file_contents.items():
        lines = source.splitlines()
        for fn_name in list(target_set) + list(all_callees):
            if fn_name in fn_ranges:
                start, end, _ = fn_ranges[fn_name]
                ctx_start = max(0, start - 4)
                ctx_end = min(len(lines), end + 2)
                chunk = "\n".join(lines[ctx_start:ctx_end])
                context_slice[f"{fp}:{fn_name}"] = chunk

    return {
        "call_chains": call_chains,
        "callback_map": callback_map,
        "state_propagation": state_prop,
        "context_slice": context_slice,
    }


def format_architecture(arch: dict, max_chars: int = 4000) -> str:
    """Format architecture context compactly for prompt injection."""
    parts = []
    parts.append("## Architecture Context")

    if arch["call_chains"]:
        parts.append("### Call Chains")
        for entry in arch["call_chains"]:
            if len(entry) == 3:
                fn, callees, label = entry
                callers = None
            else:
                fn, callees, label, callers = entry
            callee_str = ", ".join(callees[:8]) if callees else "—"
            parts.append(f"  {fn} ({label})")
            parts.append(f"    calls: {callee_str}")
            if callers:
                parts.append(f"    called by: {', '.join(callers[:8])}")
        parts.append("")

    if arch["callback_map"]:
        parts.append("### Callback Wiring")
        for text, label, line_num in arch["callback_map"][:12]:
            parts.append(f"  L{line_num} {label}: {text}")
        parts.append("")

    if arch["state_propagation"]:
        parts.append("### State Flow")
        for attr in sorted(arch["state_propagation"].keys())[:15]:
            locs = arch["state_propagation"][attr]
            files_seen = set(l[1] for l in locs)
            if len(locs) >= 2 or len(files_seen) > 1:
                first = locs[0]
                last = locs[-1]
                parts.append(f"  self.{attr}")
                parts.append(f"    at {first[1]}:L{first[2]}")
                if len(locs) > 1:
                    parts.append(f"    also at {last[1]}:L{last[2]} (+{len(locs)-2} more)")
        parts.append("")

    text = "\n".join(parts)
    if len(text) > max_chars:
        text = text[:max_chars] + "\n# ... [architecture context truncated]"
    return text
